"""Immutable, versioned quality-report persistence for M4-A2-3.2.

Quality reports are audit artefacts stored outside the authoritative Parquet
store.  A report file is named by a content fingerprint, created with a
temporary file plus an atomic no-overwrite publish, and never replaced.  The
module only reads the market store; the only write target is
<data-root>/quality-reports/<source>/<symbol>/<timeframe>/<report-id>.json.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .calendar import CALENDAR_STATUSES
from .contract import SUPPORTED_SYMBOL, SOURCE
from .errors import DataError, DataErrorCode
from .quality import (
    QUALITY_RULE_VERSION,
    QUALITY_STATUSES,
    _cross_options,
    build_quality_report,
    resolve_cross_pairs,
)
from .quality_time import parse_quality_utc_ms, quality_iso_utc, validate_quality_ms
from .store import StorePaths
from .store_manifest import STORE_NAME
from .timeframes import TIMEFRAME_ORDER

REPORT_SCHEMA_VERSION = 1
FINGERPRINT_SCHEMA_VERSION = 1
REPORTS_DIRNAME = "quality-reports"
MAX_REPORT_BYTES = 64 * 1024 * 1024
MAX_LIST_LIMIT = 1000

_REPORT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

REPORT_FIELDS = (
    "report_schema_version",
    "report_id",
    "created_at",
    "store",
    "source",
    "symbol",
    "timeframe",
    "requested_range",
    "generation",
    "manifest_hash",
    "calendar_version",
    "calendar_status",
    "calendar_sha256",
    "quality_engine_version",
    "quality_status",
    "findings",
    "counts",
    "fingerprint",
    "report_hash",
    "quality_report",
)


def _invalid(message: str, **details: object) -> DataError:
    return DataError(
        DataErrorCode.QUALITY_REPORT_INVALID, message, details=dict(details)
    )


def _conflict(message: str, **details: object) -> DataError:
    return DataError(
        DataErrorCode.QUALITY_REPORT_CONFLICT, message, details=dict(details)
    )


def _not_found(message: str, **details: object) -> DataError:
    return DataError(
        DataErrorCode.QUALITY_REPORT_NOT_FOUND, message, details=dict(details)
    )


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _sha256_value(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _require(mapping: Mapping[str, Any], fields: Sequence[str], what: str) -> None:
    missing = [field for field in fields if field not in mapping]
    if missing:
        raise _invalid(f"{what} is missing required fields", missing=missing)


def _as_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{field} must be a non-empty string")
    return value


def _as_optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _as_text(value, field)


def _as_mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _invalid(f"{field} must be an object")
    return dict(value)


def _as_int_or_none(value: object, field: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _invalid(f"{field} must be a non-negative integer or null")
    return value


def _as_sha_or_none(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _SHA_RE.fullmatch(value) is None:
        raise _invalid(f"{field} must be a lowercase sha256 hex digest or null")
    return value


def _as_sha(value: object, field: str) -> str:
    parsed = _as_sha_or_none(value, field)
    if parsed is None:
        raise _invalid(f"{field} must be a lowercase sha256 hex digest")
    return parsed


def _time_ms(value: object, field: str) -> int:
    if not isinstance(value, str) or not value:
        raise _invalid(f"{field} must be an ISO 8601 UTC timestamp")
    try:
        parsed = parse_quality_utc_ms(value)
        canonical = quality_iso_utc(parsed)
    except DataError as exc:
        raise _invalid(f"{field} is not an ISO 8601 UTC timestamp") from exc
    if canonical != value:
        raise _invalid(f"{field} is not a canonical millisecond UTC timestamp")
    return parsed


def _optional_ms(value: object, field: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise _invalid(f"{field} must be an integer UTC millisecond timestamp or null")
    return value


def _windows_alias(value: str) -> bool:
    if ":" in value or value.endswith((" ", ".")):
        return True
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(value)
    return Path(value).is_reserved()  # Python 3.11 and 3.12


def _safe_component(value: str, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or (os.name == "nt" and _windows_alias(value))
    ):
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            f"{field} is not a safe path component",
        )
    return value


def _report_id(value: object) -> str:
    if not isinstance(value, str) or _REPORT_ID_RE.fullmatch(value) is None:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "report_id must be a lowercase 64-character sha256 digest",
        )
    return value


def _is_link_or_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _resolve_child(base: Path, *parts: str) -> Path:
    # The caller anchors the path at the resolved data root. Never treat a
    # redirected child (including quality-reports itself) as a new trust root.
    candidate = base
    for part in parts:
        candidate = candidate / part
        try:
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                # Missing components are checked again after mkdir. Resolving
                # a missing Windows path concurrently with mkdir is unreliable.
                continue
            # Path equality on Windows folds case. The stored identity must
            # instead match the spelling returned by the directory scan.
            if _is_link_or_reparse(info) or candidate.resolve(strict=True).parts != candidate.parts:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT,
                    "quality-report path is redirected or has a different spelling",
                )
        except (OSError, RuntimeError) as exc:
            raise DataError(
                DataErrorCode.STORE_IO,
                "quality-report path could not be verified",
            ) from exc
    return candidate


def _check_market_links(reports: Path) -> None:
    # A real report directory can still be a Store directory through a link
    # on the market side. Check only the nodes accepted by import_staging_file,
    # including sibling timeframes, without enumerating any market files.
    market = reports.parent / "market"
    source = market / SOURCE
    symbol = source / SUPPORTED_SYMBOL
    parents = (market, source, symbol)
    for node in (*parents, *(symbol / name for name in TIMEFRAME_ORDER)):
        try:
            info = node.lstat()
        except FileNotFoundError:
            if node in parents:
                return
            continue
        except OSError as exc:
            raise DataError(
                DataErrorCode.STORE_IO, "market path could not be verified"
            ) from exc
        if not _is_link_or_reparse(info):
            continue
        try:
            # A missing target can become live during mkdir. On NTFS even its
            # spelling may change when an 8.3 alias acquires a long name.
            destination = node.resolve(strict=True)
        except FileNotFoundError as exc:
            raise DataError(
                DataErrorCode.INVALID_ARGUMENT, "market link has no existing target"
            ) from exc
        except (OSError, RuntimeError) as exc:
            raise DataError(
                DataErrorCode.STORE_IO, "market link could not be resolved"
            ) from exc
        if destination.is_relative_to(reports) or reports.is_relative_to(destination):
            raise DataError(
                DataErrorCode.INVALID_ARGUMENT,
                "quality-report directory overlaps the market store",
            )


@dataclass(frozen=True, slots=True)
class QualityReportPaths:
    """Derived report path for one source/symbol/timeframe."""

    root: Path
    source: str = SOURCE
    symbol: str = SUPPORTED_SYMBOL
    timeframe: str = "M1"

    def __post_init__(self) -> None:
        _safe_component(self.source, "source")
        _safe_component(self.symbol, "symbol")
        _safe_component(self.timeframe, "timeframe")
        if os.name == "nt":
            # A first writer must not reserve a case alias of a Store identity.
            for actual, names in (
                (self.source, (SOURCE,)),
                (self.symbol, (SUPPORTED_SYMBOL,)),
                (self.timeframe, TIMEFRAME_ORDER),
            ):
                if any(actual != name and Path(actual) == Path(name) for name in names):
                    raise DataError(
                        DataErrorCode.INVALID_ARGUMENT,
                        "quality-report directory must match the Store identity spelling",
                    )

    @classmethod
    def from_store(cls, paths: StorePaths) -> "QualityReportPaths":
        return cls(
            root=paths.root,
            source=paths.source,
            symbol=paths.symbol,
            timeframe=paths.timeframe,
        )

    @property
    def reports_root(self) -> Path:
        return _report_root(self.root)

    @property
    def dataset_dir(self) -> Path:
        return _resolve_child(
            self.reports_root, self.source, self.symbol, self.timeframe
        )

    def report_path(self, report_id: str) -> Path:
        identifier = _report_id(report_id)
        return _resolve_child(self.dataset_dir, f"{identifier}.json")


def quality_content_hash(report: Mapping[str, Any]) -> str:
    """Hash the deterministic quality result, ignoring its generated_at clock."""

    normalized = dict(report)
    normalized.pop("generated_at", None)
    return _sha256_value(normalized)


def _cross_inputs(
    report: Mapping[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, Any]] | None]:
    """Return ordered evaluated pairs and their snapshots, or None for legacy pairs."""
    cross = report.get("cross_timeframe")
    if cross is None:
        return [], []
    entries = _as_mapping(cross, "cross_timeframe").get("reports")
    if not isinstance(entries, list) or not entries:
        raise _invalid("cross_timeframe.reports must be a non-empty list")
    checks: list[dict[str, str]] = []
    snapshots: list[dict[str, Any]] = []
    for entry in entries:
        item = _as_mapping(entry, "cross_timeframe report")
        target = _as_text(item.get("target_timeframe"), "target_timeframe")
        reference = _as_text(item.get("reference_timeframe"), "reference_timeframe")
        if target == reference or report.get("timeframe") not in (target, reference):
            raise _invalid("cross-timeframe pair does not match the primary dataset")
        checks.append({"target_timeframe": target, "reference_timeframe": reference})
        if "auxiliary_input" not in item:
            continue  # v1 reports recorded the pair but no auxiliary identity.
        snapshot = _as_mapping(item["auxiliary_input"], "auxiliary_input")
        _require(
            snapshot,
            ("timeframe", "generation", "manifest_hash", "store_content_hash"),
            "auxiliary_input",
        )
        other = reference if target == report["timeframe"] else target
        if snapshot["timeframe"] != other:
            raise _invalid("auxiliary_input does not match the cross-timeframe pair")
        generation = _as_int_or_none(snapshot["generation"], "auxiliary_input.generation")
        manifest = _as_sha_or_none(snapshot["manifest_hash"], "auxiliary_input.manifest_hash")
        content = snapshot["store_content_hash"]
        if content is not None and (
            not isinstance(content, str) or not _CONTENT_HASH_RE.fullmatch(content)
        ):
            raise _invalid("invalid auxiliary_input.store_content_hash")
        if (generation is None) != (content is None) or (
            generation is not None and manifest is None
        ):
            raise _invalid("incomplete auxiliary dataset identity")
        snapshots.append(snapshot)
    if snapshots and len(snapshots) != len(checks):
        raise _invalid("only some cross-timeframe checks have auxiliary inputs")
    return checks, snapshots or None


def compute_report_input_fingerprint(
    report: Mapping[str, Any],
    *,
    cross_timeframes: Sequence[str] = (),
    auto_cross: bool = True,
    report_schema_version: int = REPORT_SCHEMA_VERSION,
) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        raise _invalid("quality report must be an object")
    requested = _as_mapping(report.get("requested"), "quality_report.requested")
    calendar = _as_mapping(report.get("calendar"), "quality_report.calendar")
    inputs = _as_mapping(report.get("inputs"), "quality_report.inputs")
    dataset = report.get("dataset")
    dataset_obj = {} if dataset is None else _as_mapping(dataset, "quality_report.dataset")
    fingerprint: dict[str, Any] = {
        "input_schema_version": 1,
        "report_schema_version": int(report_schema_version),
        "quality_engine_version": _as_text(
            report.get("rule_version"), "quality_report.rule_version"
        ),
        "store": STORE_NAME,
        "source": _as_text(report.get("source"), "quality_report.source"),
        "symbol": _as_text(report.get("symbol"), "quality_report.symbol"),
        "timeframe": _as_text(report.get("timeframe"), "quality_report.timeframe"),
        "generation": _as_int_or_none(dataset_obj.get("generation"), "generation"),
        "manifest_hash": _as_sha_or_none(
            inputs.get("manifest_sha256"), "manifest_hash"
        ),
        "store_content_hash": inputs.get("store_content_hash"),
        "requested_range": {
            "from_ms": _optional_ms(
                requested.get("from_ms"), "quality_report.requested.from_ms"
            ),
            "to_ms": _optional_ms(
                requested.get("to_ms"), "quality_report.requested.to_ms"
            ),
        },
        "calendar": {
            "version": _as_optional_text(
                calendar.get("calendar_version"), "calendar_version"
            ),
            "status": _as_text(
                calendar.get("verification_status"), "calendar_status"
            ),
            "sha256": _as_sha_or_none(
                inputs.get("calendar_sha256"), "calendar_sha256"
            ),
        },
        "quality_options": {
            "cross_timeframes": [str(item) for item in cross_timeframes],
            "auto_cross": bool(auto_cross),
        },
    }
    # Preserve v1 input structure for historical verification and single-series
    # checks. New engine evidence still affects the ID via the content hash.
    checks, snapshots = _cross_inputs(report)
    if checks and snapshots is not None:
        fingerprint["input_schema_version"] = 2
        fingerprint["effective_cross_checks"] = checks
        fingerprint["auxiliary_inputs"] = snapshots
    return fingerprint


def compute_report_fingerprint(
    report: Mapping[str, Any],
    *,
    cross_timeframes: Sequence[str] = (),
    auto_cross: bool = True,
    report_schema_version: int = REPORT_SCHEMA_VERSION,
) -> dict[str, Any]:
    return {
        "fingerprint_schema_version": FINGERPRINT_SCHEMA_VERSION,
        "input": compute_report_input_fingerprint(
            report,
            cross_timeframes=cross_timeframes,
            auto_cross=auto_cross,
            report_schema_version=report_schema_version,
        ),
        "quality_content_hash": quality_content_hash(report),
    }


def _report_id_for_fingerprint(fingerprint: Mapping[str, Any]) -> str:
    return _sha256_value(fingerprint)


def _report_hash(record: Mapping[str, Any]) -> str:
    payload = dict(record)
    payload.pop("report_hash", None)
    return _sha256_value(payload)


def _record_content_hash(record: Mapping[str, Any]) -> str:
    """Hash everything except the volatile creation clock and whole-file hash."""

    normalized = dict(record)
    normalized.pop("created_at", None)
    normalized.pop("report_hash", None)
    quality = normalized.get("quality_report")
    if isinstance(quality, Mapping):
        quality_copy = dict(quality)
        quality_copy.pop("generated_at", None)
        normalized["quality_report"] = quality_copy
    return _sha256_value(normalized)


def build_report_record(
    report: Mapping[str, Any],
    *,
    cross_timeframes: Sequence[str] = (),
    auto_cross: bool = True,
) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        raise _invalid("quality report must be an object")
    generated_at = report.get("generated_at")
    created_at = quality_iso_utc(_time_ms(generated_at, "quality_report.generated_at"))
    requested = _as_mapping(report.get("requested"), "quality_report.requested")
    calendar = _as_mapping(report.get("calendar"), "quality_report.calendar")
    inputs = _as_mapping(report.get("inputs"), "quality_report.inputs")
    dataset = report.get("dataset")
    dataset_obj = {} if dataset is None else _as_mapping(dataset, "quality_report.dataset")
    findings = report.get("issues")
    if not isinstance(findings, list):
        raise _invalid("quality_report.issues must be a list")
    fingerprint = compute_report_fingerprint(
        report,
        cross_timeframes=cross_timeframes,
        auto_cross=auto_cross,
    )
    if (
        report.get("cross_timeframe") is not None
        and "auxiliary_inputs" not in fingerprint["input"]
    ):
        raise _invalid("new cross-timeframe reports require auxiliary dataset identities")
    record: dict[str, Any] = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "report_id": _report_id_for_fingerprint(fingerprint),
        "created_at": created_at,
        "store": STORE_NAME,
        "source": _as_text(report.get("source"), "quality_report.source"),
        "symbol": _as_text(report.get("symbol"), "quality_report.symbol"),
        "timeframe": _as_text(report.get("timeframe"), "quality_report.timeframe"),
        "requested_range": dict(requested),
        "generation": _as_int_or_none(dataset_obj.get("generation"), "generation"),
        "manifest_hash": _as_sha_or_none(
            inputs.get("manifest_sha256"), "manifest_hash"
        ),
        "calendar_version": _as_optional_text(
            calendar.get("calendar_version"), "calendar_version"
        ),
        "calendar_status": _as_text(
            calendar.get("verification_status"), "calendar_status"
        ),
        "calendar_sha256": _as_sha_or_none(
            inputs.get("calendar_sha256"), "calendar_sha256"
        ),
        "quality_engine_version": _as_text(
            report.get("rule_version"), "quality_report.rule_version"
        ),
        "quality_status": _as_text(
            report.get("status"), "quality_report.status"
        ),
        "findings": findings,
        "counts": dict(report.get("counts") or {}),
        "fingerprint": fingerprint,
        "quality_report": dict(report),
    }
    record["report_hash"] = _report_hash(record)
    _validate_record(record, expected_id=record["report_id"])
    return record


def _request_alias(ms: int, *, legacy: bool) -> str:
    if not legacy:
        return quality_iso_utc(ms)
    # Reproduce the original v1 writer's binary seconds and microsecond
    # rounding, without relying on the host C runtime's timestamp range.
    instant = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=validate_quality_ms(ms) / 1000)
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _validate_requested_range(
    value: object, *, legacy: bool, coverage: object = None,
) -> dict[str, Any]:
    requested = _as_mapping(value, "requested_range")
    summary = {} if coverage is None else _as_mapping(coverage, "quality_report.coverage")
    for field in ("from_ms", "to_ms"):
        if field not in requested:
            raise _invalid("requested_range is missing required fields", missing=[field])
    start = _optional_ms(requested.get("from_ms"), "requested_range.from_ms")
    end = _optional_ms(requested.get("to_ms"), "requested_range.to_ms")
    for key, expected in (("from", start), ("to", end)):
        # Milliseconds must be representable even when the ISO alias is absent.
        # Formatting directly avoids floating-point truncation on parsing.
        try:
            canonical = _request_alias(expected, legacy=legacy) if expected is not None else None
        except (DataError, OverflowError) as exc:
            raise _invalid(f"requested_range.{key}_ms is out of range") from exc
        if key in requested and requested[key] != canonical:
            raise _invalid(f"requested_range.{key} disagrees with {key}_ms")
        # Only requested_* mirrors the request. Effective bounds may be inferred.
        alias = f"requested_{key}"
        if alias in summary and summary[alias] != canonical:
            raise _invalid(f"coverage.{alias} disagrees with {key}_ms")
    if start is not None and end is not None and start >= end:
        raise _invalid("requested_range.from_ms must be earlier than to_ms")
    if requested.get("boundary") not in (None, "[from,to)"):
        raise _invalid("requested_range.boundary must be [from,to)")
    return requested


def _validate_record(
    record: Mapping[str, Any], *, expected_id: str | None = None
) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise _invalid("quality report record must be an object")
    _require(record, REPORT_FIELDS, "quality report record")
    version = _as_int_or_none(record.get("report_schema_version"), "report_schema_version")
    if version != REPORT_SCHEMA_VERSION:
        raise _invalid("unsupported report_schema_version")
    if record.get("store") != STORE_NAME:
        raise _invalid("unexpected store identity")
    record_id = _as_sha(record.get("report_id"), "report_id")
    if expected_id is not None and record_id != expected_id:
        raise _invalid("report_id does not match the report filename")

    source = _as_text(record.get("source"), "source")
    symbol = _as_text(record.get("symbol"), "symbol")
    timeframe = _as_text(record.get("timeframe"), "timeframe")
    created_at = quality_iso_utc(_time_ms(record.get("created_at"), "created_at"))
    generation = _as_int_or_none(record.get("generation"), "generation")
    manifest_hash = _as_sha_or_none(record.get("manifest_hash"), "manifest_hash")
    calendar_version = _as_optional_text(
        record.get("calendar_version"), "calendar_version"
    )
    calendar_status = _as_text(record.get("calendar_status"), "calendar_status")
    if calendar_status not in CALENDAR_STATUSES:
        raise _invalid("unknown calendar_status")
    calendar_sha256 = _as_sha_or_none(
        record.get("calendar_sha256"), "calendar_sha256"
    )
    engine_version = _as_text(
        record.get("quality_engine_version"), "quality_engine_version"
    )
    quality_status = _as_text(record.get("quality_status"), "quality_status")
    if quality_status not in QUALITY_STATUSES:
        raise _invalid("unknown quality_status")
    findings = record.get("findings")
    if not isinstance(findings, list) or not all(
        isinstance(item, Mapping) for item in findings
    ):
        raise _invalid("findings must be a list of objects")

    fingerprint = _as_mapping(record.get("fingerprint"), "fingerprint")
    _require(
        fingerprint,
        ("fingerprint_schema_version", "input", "quality_content_hash"),
        "fingerprint",
    )
    fingerprint_version = _as_int_or_none(
        fingerprint.get("fingerprint_schema_version"), "fingerprint_schema_version"
    )
    if fingerprint_version != FINGERPRINT_SCHEMA_VERSION:
        raise _invalid("unsupported fingerprint_schema_version")
    fingerprint_input = _as_mapping(fingerprint.get("input"), "fingerprint.input")
    options = _as_mapping(
        fingerprint_input.get("quality_options"), "fingerprint.input.quality_options"
    )
    cross_timeframes = options.get("cross_timeframes")
    if not isinstance(cross_timeframes, list) or not all(
        isinstance(item, str) for item in cross_timeframes
    ):
        raise _invalid("fingerprint.input.quality_options.cross_timeframes is invalid")
    auto_cross = options.get("auto_cross")
    if not isinstance(auto_cross, bool):
        raise _invalid("fingerprint.input.quality_options.auto_cross is invalid")

    quality = _as_mapping(record.get("quality_report"), "quality_report")
    quality_version = _as_int_or_none(
        quality.get("report_schema_version"), "quality_report.report_schema_version"
    )
    if quality_version != version:
        raise _invalid("quality_report.report_schema_version is inconsistent")
    if quality.get("rule_version") != engine_version:
        raise _invalid("quality_engine_version does not match the quality report")
    # Older v1 records carry only the caller's label. Never fill a missing
    # marker with the active version: it would also change the content hash.
    if "engine_version" in quality:
        _as_text(quality["engine_version"], "quality_report.engine_version")
    # The caller label cannot opt a new record into legacy timestamp handling.
    legacy = quality.get("engine_version") in (None, "a2-3.1.0", "a2-3.1.1")
    requested = _validate_requested_range(record.get("requested_range"), legacy=legacy)
    if quality.get("status") != quality_status:
        raise _invalid("quality_status does not match the quality report")
    if quality.get("issues") != findings:
        raise _invalid("findings do not match the quality report")
    counts = _as_mapping(record.get("counts"), "counts")
    quality_counts = _as_mapping(quality.get("counts"), "quality_report.counts")
    _require(counts, ("errors", "warnings", "info", "issues_omitted", "total"), "counts")
    for values in (counts, quality_counts):
        if any(type(value) is not int or value < 0 for value in values.values()):
            raise _invalid("counts must contain only non-negative integers")
    if counts != quality_counts:
        raise _invalid("counts do not match the quality report")
    # The engine counts severities only for retained issues (quality._finalize).
    severities: Counter[str] = Counter()
    for finding in findings:
        severity = finding.get("severity")
        if severity not in ("error", "warning", "info"):
            raise _invalid("unknown finding severity")
        severities[severity] += 1
    if (
        counts["errors"] != severities["error"]
        or counts["warnings"] != severities["warning"]
        or counts["info"] != severities["info"]
        or counts["total"] != len(findings) + counts["issues_omitted"]
    ):
        raise _invalid("counts are inconsistent with retained and omitted findings")
    if quality.get("source") != source or quality.get("symbol") != symbol:
        raise _invalid("quality report identity does not match the record")
    if quality.get("timeframe") != timeframe:
        raise _invalid("quality report timeframe does not match the record")
    quality_requested = _validate_requested_range(
        quality.get("requested"), legacy=legacy, coverage=quality.get("coverage")
    )
    if quality_requested.get("from_ms") != requested.get("from_ms") or (
        quality_requested.get("to_ms") != requested.get("to_ms")
    ):
        raise _invalid("requested_range does not match the quality report")
    if quality.get("generated_at") != created_at:
        raise _invalid("created_at does not match the quality report generated_at")
    quality_calendar = _as_mapping(
        quality.get("calendar"), "quality_report.calendar"
    )
    if quality_calendar.get("calendar_version") != calendar_version:
        raise _invalid("calendar_version does not match the quality report")
    if quality_calendar.get("verification_status") != calendar_status:
        raise _invalid("calendar_status does not match the quality report")
    quality_inputs = _as_mapping(quality.get("inputs"), "quality_report.inputs")
    if quality_inputs.get("calendar_sha256") != calendar_sha256:
        raise _invalid("calendar_sha256 does not match the quality report")
    if quality_inputs.get("manifest_sha256") != manifest_hash:
        raise _invalid("manifest_hash does not match the quality report")
    quality_dataset = quality.get("dataset")
    quality_generation = None
    if quality_dataset is not None:
        quality_generation = _as_mapping(
            quality_dataset, "quality_report.dataset"
        ).get("generation")
    if quality_generation != generation:
        raise _invalid("generation does not match the quality report")

    expected_input = compute_report_input_fingerprint(
        quality,
        cross_timeframes=cross_timeframes,
        auto_cross=auto_cross,
        report_schema_version=int(record["report_schema_version"]),
    )
    # Compare the same representation used for IDs. Python container equality
    # treats true, 1 and 1.0 as interchangeable, including in auxiliary inputs.
    if _canonical(fingerprint_input) != _canonical(expected_input):
        raise _invalid("fingerprint.input does not match the quality report")
    expected_content_hash = quality_content_hash(quality)
    if fingerprint.get("quality_content_hash") != expected_content_hash:
        raise _invalid("quality_content_hash does not match the quality report")
    if _report_id_for_fingerprint(fingerprint) != record_id:
        raise _invalid("report_id does not match the report fingerprint")

    report_hash = _as_sha(record.get("report_hash"), "report_hash")
    if report_hash != _report_hash(record):
        raise _invalid("report_hash does not match the report content")
    return dict(record)


def _finite_float(token: str) -> float:
    # Reject both nonstandard JSON constants and exponents that overflow float.
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite number in quality report")
    return value


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _invalid("quality report contains a duplicate JSON key")
    return fields


def load_quality_report(path: Path, *, expected_id: str | None = None) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise _not_found("quality report does not exist", path=path.name) from exc
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO, "quality report could not be inspected",
            details={"path": path.name},
        ) from exc
    if size > MAX_REPORT_BYTES:
        raise _invalid("quality report exceeds the size limit", path=path.name)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "quality report could not be read",
            details={"path": path.name},
        ) from exc
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=_finite_float,
            parse_float=_finite_float,
            object_pairs_hook=_unique_fields,
        )
        return _validate_record(payload, expected_id=expected_id)
    except RecursionError as exc:
        raise _invalid("quality report is nested too deeply", path=path.name) from exc
    except ValueError as exc:
        raise _invalid("quality report is not valid UTF-8 JSON", path=path.name) from exc
    except DataError as exc:
        if exc.code == DataErrorCode.QUALITY_REPORT_INVALID:
            details = dict(exc.details)
            details.setdefault("path", path.name)
            raise DataError(
                DataErrorCode.QUALITY_REPORT_INVALID,
                exc.message,
                details=details,
            ) from exc
        raise


def _serialize_record(record: Mapping[str, Any]) -> bytes:
    text = json.dumps(
        record,
        indent=2,
        sort_keys=True,
        ensure_ascii=True,
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _adopt_existing(
    target: Path,
    record: Mapping[str, Any],
    *,
    expected_id: str,
) -> dict[str, Any]:
    existing = load_quality_report(target, expected_id=expected_id)
    if existing.get("fingerprint") != record.get("fingerprint"):
        raise _conflict(
            "an existing report has the same report_id but a different fingerprint",
            report_id=expected_id,
        )
    if _record_content_hash(existing) != _record_content_hash(record):
        raise _conflict(
            "an existing report has the same report_id but different content",
            report_id=expected_id,
        )
    return existing


def _publish_record(
    paths: QualityReportPaths, record: Mapping[str, Any]
) -> dict[str, Any]:
    identifier = _report_id(record.get("report_id"))
    target = paths.report_path(identifier)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "quality report directory could not be created",
        ) from exc

    # Recheck the actual directory names after any concurrent first writers.
    target = paths.report_path(identifier)
    if target.exists():
        existing = _adopt_existing(target, record, expected_id=identifier)
        return {
            "written": False,
            "idempotent": True,
            "report_id": identifier,
            "path": str(target),
            "record": existing,
        }

    descriptor = -1
    temp_name: str | None = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{identifier}.", suffix=".tmp", dir=str(target.parent)
        )
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(_serialize_record(record))
            handle.flush()
            os.fsync(handle.fileno())
        temp_path = Path(temp_name)
        load_quality_report(temp_path, expected_id=identifier)
        target = paths.report_path(identifier)
        try:
            os.link(temp_path, target)
        except FileExistsError:
            existing = _adopt_existing(target, record, expected_id=identifier)
            return {
                "written": False,
                "idempotent": True,
                "report_id": identifier,
                "path": str(target),
                "record": existing,
            }
        except OSError as exc:
            raise DataError(
                DataErrorCode.STORE_IO,
                "quality report could not be published atomically; "
                "the filesystem must support hard links for no-overwrite publish",
            ) from exc
        _fsync_directory(target.parent)
        return {
            "written": True,
            "idempotent": False,
            "report_id": identifier,
            "path": str(target),
            "record": dict(record),
        }
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "quality report could not be written",
        ) from exc
    finally:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temp_name is not None:
            try:
                Path(temp_name).unlink()
            except OSError:
                pass


def _validate_evaluated_pairs(timeframe: str, record: Mapping[str, Any]) -> None:
    """Reject unusable pairs at publication and replay, preserving history verification."""
    cross = record["quality_report"].get("cross_timeframe")
    if cross is None:
        return
    for check in cross["reports"]:
        target = check["target_timeframe"]
        reference = check["reference_timeframe"]
        if (
            target not in TIMEFRAME_ORDER or reference not in TIMEFRAME_ORDER
            or TIMEFRAME_ORDER.index(target) <= TIMEFRAME_ORDER.index(reference)
            or (timeframe != "M1" and target != timeframe)
        ):
            raise _invalid("invalid cross pair")


def persist_quality_report(
    paths: StorePaths | QualityReportPaths,
    report: Mapping[str, Any],
    *,
    cross_timeframes: Iterable[str] = (),
    auto_cross: bool = True,
) -> dict[str, Any]:
    options = _cross_options(cross_timeframes)
    resolve_cross_pairs(paths.timeframe, options, auto_cross, m1_available=False)
    report_paths = (
        paths
        if isinstance(paths, QualityReportPaths)
        else QualityReportPaths.from_store(paths)
    )
    record = build_report_record(
        report,
        cross_timeframes=options,
        auto_cross=auto_cross,
    )
    identity = (record["source"], record["symbol"], record["timeframe"])
    destination = (report_paths.source, report_paths.symbol, report_paths.timeframe)
    if identity != destination:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "quality report identity does not match the destination directory",
            details={
                "report": "/".join(identity),
                "destination": "/".join(destination),
            },
        )
    _validate_evaluated_pairs(paths.timeframe, record)
    return _publish_record(report_paths, record)


def generate_and_persist_quality_report(
    paths: StorePaths,
    calendar: object | None = None,
    *,
    requested_from: int | None = None,
    requested_to: int | None = None,
    cross_timeframes: Iterable[str] | None = None,
    auto_cross: bool = True,
    rule_version: str = QUALITY_RULE_VERSION,
    now_ms: int | None = None,
) -> dict[str, Any]:
    options = _cross_options(cross_timeframes)
    report = build_quality_report(
        paths,
        calendar,
        requested_from=requested_from,
        requested_to=requested_to,
        cross_timeframes=options,
        auto_cross=auto_cross,
        rule_version=rule_version,
        now_ms=now_ms,
    )
    result = persist_quality_report(
        paths,
        report,
        cross_timeframes=options,
        auto_cross=auto_cross,
    )
    return {
        **result,
        "quality_report": report,
    }


def _relative(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.name


def _summary(record: Mapping[str, Any], path: Path | None, base: Path) -> dict[str, Any]:
    return {
        "report_id": record["report_id"],
        "created_at": record["created_at"],
        "source": record["source"],
        "symbol": record["symbol"],
        "timeframe": record["timeframe"],
        "requested_range": record["requested_range"],
        "generation": record["generation"],
        "manifest_hash": record["manifest_hash"],
        "calendar_version": record["calendar_version"],
        "calendar_status": record["calendar_status"],
        "quality_engine_version": record["quality_engine_version"],
        "engine_version": record["quality_report"].get("engine_version"),
        "quality_options": record["fingerprint"]["input"]["quality_options"],
        "quality_status": record["quality_status"],
        "counts": record["counts"],
        "path": _relative(path, base) if path is not None else None,
    }


def _report_root(root: Path) -> Path:
    reports = _resolve_child(root.resolve(), REPORTS_DIRNAME)
    _check_market_links(reports)
    return reports


def _history_scan_error(base: Path, path: Path) -> DataError:
    return DataError(
        DataErrorCode.STORE_IO,
        "quality report history could not be fully inspected",
        details={"path": _relative(path, base)},
    )


def _history_files(base: Path, pattern: str) -> Iterator[Path]:
    from errno import ELOOP

    # Only a missing root at the start of a scan means empty history.
    try:
        info = base.stat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise _history_scan_error(base, base) from exc
    if not stat.S_ISDIR(info.st_mode):
        raise _history_scan_error(base, base)

    # Prune links before descending, including Windows junctions on Python 3.11.
    pending = [base]
    while pending:
        directory = pending.pop()
        try:
            if directory.resolve(strict=True) != directory:
                continue
            children = list(directory.iterdir())
        except (OSError, RuntimeError) as exc:
            raise _history_scan_error(base, directory) from exc
        for path in children:
            linked = False
            try:
                info = path.lstat()
                linked = _is_link_or_reparse(info)
                if stat.S_ISDIR(info.st_mode):
                    if not linked:
                        pending.append(path)
                elif (
                    path.match(pattern)
                    and base in path.resolve(strict=True).parents
                    and stat.S_ISREG(path.stat().st_mode)
                ):
                    yield path
            except (OSError, RuntimeError) as exc:
                # A publisher may remove its temporary file mid-scan. Broken
                # links and link loops are not report candidates either.
                if isinstance(exc, FileNotFoundError) and (linked or path.match("*.tmp")):
                    continue
                if linked and (
                    isinstance(exc, RuntimeError)
                    or exc.errno == ELOOP
                    or getattr(exc, "winerror", None) == 1921  # ERROR_CANT_RESOLVE_FILENAME
                ):
                    continue
                raise _history_scan_error(base, path) from exc


def _validate_history_filters(
    source: str | None, symbol: str | None, timeframe: str | None
) -> None:
    for field, value in (("source", source), ("symbol", symbol), ("timeframe", timeframe)):
        if value is not None:
            _safe_component(value, field)


def _matching_report_paths(
    base: Path,
    pattern: str,
    *,
    source: str | None,
    symbol: str | None,
    timeframe: str | None,
) -> list[Path]:
    found: list[Path] = []
    filters = (source, symbol, timeframe)
    for path in _history_files(base, pattern):
        if path.name.startswith("."):
            continue
        # Leave depth validation to _validate_report_location so misplaced files
        # are diagnosed as invalid by both scans and single-id lookups.
        parts = path.parent.relative_to(base).parts
        if any(
            value is not None and (index >= len(parts) or parts[index] != value)
            for index, value in enumerate(filters)
        ):
            continue
        found.append(path)
    return found


def _validate_report_location(base: Path, path: Path, record: Mapping[str, Any]) -> None:
    if path.name != f"{record['report_id']}.json":
        raise _invalid(
            "report_id does not match the report filename",
            path=_relative(path, base),
            report_id=record["report_id"],
        )
    identity = (record["source"], record["symbol"], record["timeframe"])
    if identity != path.parent.relative_to(base).parts:
        raise _invalid(
            "quality report identity does not match its directory",
            path=_relative(path, base),
            report_id=record["report_id"],
        )


def _scan_reports(
    root: Path,
    *,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
) -> tuple[Path, list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    _validate_history_filters(source, symbol, timeframe)
    base = _report_root(root)
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    orphans: list[str] = []
    for path in _history_files(base, "*.tmp"):
        orphans.append(_relative(path, base))
    loaded: list[tuple[Path, dict[str, Any]]] = []
    seen: Counter[str] = Counter()
    for path in _matching_report_paths(
        base, "*.json", source=source, symbol=symbol, timeframe=timeframe
    ):
        try:
            record = load_quality_report(path, expected_id=path.stem)
        except DataError as exc:
            if exc.code == DataErrorCode.STORE_IO:
                raise _history_scan_error(base, path) from exc
            invalid.append(
                {"path": _relative(path, base), "code": exc.code.value, "message": exc.message}
            )
            continue
        seen[record["report_id"]] += 1
        loaded.append((path, record))

    # Check duplicates first so a misplaced copy still invalidates both files.
    for path, record in loaded:
        report_id = record["report_id"]
        if seen[report_id] > 1:
            invalid.append(
                {
                    "path": _relative(path, base),
                    "code": "duplicate_report_id",
                    "message": "the same report_id exists in more than one file",
                    "report_id": report_id,
                }
            )
            continue
        try:
            _validate_report_location(base, path, record)
        except DataError as exc:
            invalid.append(
                {"path": _relative(path, base), "code": exc.code.value, "message": exc.message}
            )
            continue
        valid.append({"path": path, "record": record})
    return base, valid, invalid, sorted(set(orphans))


def _overlaps(
    report_from: int | None,
    report_to: int | None,
    query_from: int | None,
    query_to: int | None,
) -> bool:
    if query_from is not None and report_to is not None and report_to <= query_from:
        return False
    if query_to is not None and report_from is not None and report_from >= query_to:
        return False
    return True


def _validate_window(start: int | None, end: int | None, label: str) -> None:
    for value in (start, end):
        if value is not None:
            validate_quality_ms(value)
    if start is not None and end is not None and start >= end:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            f"{label} start must be strictly earlier than its end",
        )


def list_quality_reports(
    root: Path,
    *,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
    requested_from: int | None = None,
    requested_to: int | None = None,
    created_from: int | None = None,
    created_to: int | None = None,
    quality_status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    if quality_status is not None and quality_status not in QUALITY_STATUSES:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "unknown quality status filter"
        )
    _validate_window(requested_from, requested_to, "requested range")
    _validate_window(created_from, created_to, "created range")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIST_LIMIT:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            f"limit must be between 1 and {MAX_LIST_LIMIT}",
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "offset must be non-negative")

    base, valid, invalid, orphans = _scan_reports(
        root, source=source, symbol=symbol, timeframe=timeframe
    )
    selected: list[dict[str, Any]] = []
    for item in valid:
        record = item["record"]
        requested = record["requested_range"]
        if not _overlaps(
            requested.get("from_ms"), requested.get("to_ms"), requested_from, requested_to
        ):
            continue
        created = parse_quality_utc_ms(record["created_at"])
        if created_from is not None and created < created_from:
            continue
        if created_to is not None and created >= created_to:
            continue
        if quality_status is not None and record["quality_status"] != quality_status:
            continue
        selected.append(_summary(record, item["path"], base))
    selected.sort(key=lambda item: (item["created_at"], item["report_id"]), reverse=True)
    total = len(selected)
    return {
        "ok": not invalid,
        "reports": selected[offset : offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
        "invalid_reports": invalid,
        "orphaned_temp_files": orphans,
    }


def _find_report_paths(
    root: Path,
    report_id: str,
    *,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
) -> tuple[Path, list[Path]]:
    identifier = _report_id(report_id)
    _validate_history_filters(source, symbol, timeframe)
    base = _report_root(root)
    found = _matching_report_paths(
        base, f"{identifier}.json", source=source, symbol=symbol, timeframe=timeframe
    )
    return base, sorted(found)


def get_quality_report(
    root: Path,
    report_id: str,
    *,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
) -> dict[str, Any]:
    identifier = _report_id(report_id)
    base, found = _find_report_paths(
        root,
        identifier,
        source=source,
        symbol=symbol,
        timeframe=timeframe,
    )
    if not found:
        raise _not_found("quality report does not exist", report_id=identifier)
    if len(found) > 1:
        raise _invalid(
            "the same report_id exists in more than one report file",
            report_id=identifier,
            paths=[_relative(path, base) for path in found],
        )
    record = load_quality_report(found[0], expected_id=identifier)
    _validate_report_location(base, found[0], record)
    return record


def verify_quality_reports(
    root: Path,
    *,
    report_id: str | None = None,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
) -> dict[str, Any]:
    if report_id is not None:
        identifier = _report_id(report_id)
        base, found = _find_report_paths(
            root,
            identifier,
            source=source,
            symbol=symbol,
            timeframe=timeframe,
        )
        if len(found) != 1:
            code = (
                DataErrorCode.QUALITY_REPORT_NOT_FOUND
                if not found
                else DataErrorCode.QUALITY_REPORT_INVALID
            )
            message = (
                "quality report does not exist"
                if not found
                else "the same report_id exists in more than one report file"
            )
            return {
                "ok": False,
                "checked": 1,
                "valid": [],
                "invalid": [
                    {
                        "path": identifier,
                        "code": code.value,
                        "message": message,
                    }
                ],
                "orphaned_temp_files": [],
            }
        try:
            record = load_quality_report(found[0], expected_id=identifier)
            _validate_report_location(base, found[0], record)
        except DataError as exc:
            return {
                "ok": False,
                "checked": 1,
                "valid": [],
                "invalid": [
                    {
                        "path": _relative(found[0], base),
                        "code": exc.code.value,
                        "message": exc.message,
                    }
                ],
                "orphaned_temp_files": [],
            }
        return {
            "ok": True,
            "checked": 1,
            "valid": [_summary(record, found[0], base)],
            "invalid": [],
            "orphaned_temp_files": [],
        }
    base, valid, invalid, orphans = _scan_reports(
        root, source=source, symbol=symbol, timeframe=timeframe
    )
    return {
        "ok": not invalid,
        "checked": len(valid) + len(invalid),
        "valid": [_summary(item["record"], item["path"], base) for item in valid],
        "invalid": invalid,
        "orphaned_temp_files": orphans,
    }


def _dimension(base: object, target: object) -> dict[str, Any]:
    return {"base": base, "target": target, "changed": base != target}


def _cross_results(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Keep the ordered check results, including examples, apart from input revisions."""
    cross = record["quality_report"].get("cross_timeframe")
    if cross is None:
        return []
    return [
        {key: value for key, value in check.items() if key != "auxiliary_input"}
        for check in cross["reports"]
    ]


def _findings(
    base: Mapping[str, Any], target: Mapping[str, Any]
) -> dict[str, Any]:
    # Findings are compared as a multiset: two identical issue objects are two
    # findings, not one. The engine usually emits unique issues, but comparison
    # must not silently collapse a duplicate.
    base_map: dict[str, Any] = {}
    target_map: dict[str, Any] = {}
    base_counts: Counter[str] = Counter()
    target_counts: Counter[str] = Counter()
    for item in base["findings"]:
        key = _sha256_value(item)
        base_map[key] = item
        base_counts[key] += 1
    for item in target["findings"]:
        key = _sha256_value(item)
        target_map[key] = item
        target_counts[key] += 1

    added: list[Any] = []
    resolved: list[Any] = []
    persistent: list[Any] = []
    for key in target_counts:
        extra = target_counts[key] - base_counts.get(key, 0)
        if extra > 0:
            added.extend([target_map[key]] * extra)
        shared = min(target_counts[key], base_counts.get(key, 0))
        if shared:
            persistent.extend([target_map[key]] * shared)
    for key in base_counts:
        extra = base_counts[key] - target_counts.get(key, 0)
        if extra > 0:
            resolved.extend([base_map[key]] * extra)

    return {
        "added": added,
        "resolved": resolved,
        "persistent": persistent,
        "counts": {
            "added": len(added),
            "resolved": len(resolved),
            "persistent": len(persistent),
            "base": len(base["findings"]),
            "target": len(target["findings"]),
        },
    }


def compare_quality_reports(
    root: Path,
    base_report_id: str,
    target_report_id: str,
    *,
    source: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
) -> dict[str, Any]:
    base = get_quality_report(
        root, base_report_id, source=source, symbol=symbol, timeframe=timeframe
    )
    target = get_quality_report(
        root, target_report_id, source=source, symbol=symbol, timeframe=timeframe
    )
    reasons: list[str] = []
    if base["report_schema_version"] != target["report_schema_version"]:
        reasons.append("report_schema_version_changed")
    if base["source"] != target["source"]:
        reasons.append("source_changed")
    if base["symbol"] != target["symbol"]:
        reasons.append("symbol_changed")
    if base["timeframe"] != target["timeframe"]:
        reasons.append("timeframe_changed")
    base_requested = base["requested_range"]
    target_requested = target["requested_range"]
    if base_requested.get("from_ms") != target_requested.get("from_ms") or (
        base_requested.get("to_ms") != target_requested.get("to_ms")
    ):
        reasons.append("requested_range_changed")
    engine = _dimension(
        base["quality_report"].get("engine_version"),
        target["quality_report"].get("engine_version"),
    )
    if engine["changed"] or base["quality_engine_version"] != target["quality_engine_version"]:
        reasons.append("quality_engine_version_changed")
    options = _dimension(
        base["fingerprint"]["input"]["quality_options"],
        target["fingerprint"]["input"]["quality_options"],
    )
    if options["changed"]:
        reasons.append("quality_options_changed")
    base_checks, base_aux = _cross_inputs(base["quality_report"])
    target_checks, target_aux = _cross_inputs(target["quality_report"])
    checks = _dimension(base_checks, target_checks)
    if checks["changed"] and not options["changed"]:
        reasons.append("effective_cross_checks_changed")
    legacy_cross = base_aux is None or target_aux is None
    if legacy_cross:
        reasons.append("auxiliary_inputs_unavailable")
    if base["counts"]["issues_omitted"] or target["counts"]["issues_omitted"]:
        reasons.append("findings_truncated")
    comparable = not reasons

    dimensions = {
        "generation": _dimension(base["generation"], target["generation"]),
        "manifest_hash": _dimension(base["manifest_hash"], target["manifest_hash"]),
        "store_content_hash": _dimension(
            base["quality_report"]["inputs"].get("store_content_hash"),
            target["quality_report"]["inputs"].get("store_content_hash"),
        ),
        "calendar_version": _dimension(
            base["calendar_version"], target["calendar_version"]
        ),
        "calendar_status": _dimension(
            base["calendar_status"], target["calendar_status"]
        ),
        "calendar_sha256": _dimension(
            base["calendar_sha256"], target["calendar_sha256"]
        ),
        "quality_engine_version": _dimension(
            base["quality_engine_version"], target["quality_engine_version"]
        ),
        "engine_version": engine,
        "quality_options": options,
        "effective_cross_checks": checks,
        "auxiliary_inputs": _dimension(base_aux, target_aux),
        "findings_total": _dimension(base["counts"]["total"], target["counts"]["total"]),
        "issues_omitted": _dimension(
            base["counts"]["issues_omitted"], target["counts"]["issues_omitted"]
        ),
        "report_schema_version": _dimension(
            base["report_schema_version"], target["report_schema_version"]
        ),
        "quality_status": _dimension(
            base["quality_status"], target["quality_status"]
        ),
    }
    primary_changed = any(
        dimensions[key]["changed"]
        for key in ("generation", "manifest_hash", "store_content_hash")
    )
    if legacy_cross:
        auxiliary_changed = None
    elif options["changed"]:
        # New requests alone do not prove a data change. Compare shared inputs.
        previous = {item["timeframe"]: item for item in base_aux}
        auxiliary_changed = any(
            item["timeframe"] in previous and item != previous[item["timeframe"]]
            for item in target_aux
        )
    elif checks["changed"] and (not base["generation"] or not target["generation"]):
        # A missing or invalid primary (None) or empty one (0) skips all checks.
        # That report supplies no evidence about auxiliary availability.
        auxiliary_changed = None
    else:
        # With identical options, M1 availability itself affects auto-cross.
        auxiliary_changed = base_aux != target_aux
    data_changed = primary_changed or auxiliary_changed
    calendar_changed = any(
        dimensions[key]["changed"]
        for key in ("calendar_version", "calendar_status", "calendar_sha256")
    )
    status_changed = dimensions["quality_status"]["changed"]
    summary = {
        "data_changed": data_changed,
        "auxiliary_data_changed": auxiliary_changed,
        "effective_cross_checks_changed": checks["changed"],
        "findings_total_changed": dimensions["findings_total"]["changed"],
        "calendar_changed": calendar_changed,
        "quality_engine_changed": engine["changed"] or dimensions["quality_engine_version"]["changed"],
        "quality_options_changed": options["changed"],
        "report_schema_changed": dimensions["report_schema_version"]["changed"],
        "quality_status_changed": status_changed,
    }

    result: dict[str, Any] = {
        "ok": True,
        "status": "COMPARABLE" if comparable else "NOT_COMPARABLE",
        "comparable": comparable,
        "reasons": reasons,
        "base": _summary(base, None, Path(".")),
        "target": _summary(target, None, Path(".")),
        "dimensions": dimensions,
        "quality_status_change": {
            "changed": status_changed,
            "from": base["quality_status"],
            "to": target["quality_status"],
        },
    }
    if comparable:
        findings = _findings(base, target)
        # Older findings can have identical counts without naming the affected pair.
        cross_changed = _cross_results(base) != _cross_results(target)
        findings_changed = bool(findings["counts"]["added"] or findings["counts"]["resolved"])
        result["findings"] = findings
        result["change_summary"] = {
            **summary,
            "cross_timeframe_result_changed": cross_changed,
            "findings_changed": findings_changed,
            "quality_result_changed": status_changed or cross_changed or findings_changed,
        }
    else:
        result["findings"] = None
        result["change_summary"] = {
            **summary,
            "cross_timeframe_result_changed": None,
            "findings_changed": None,
            "quality_result_changed": None,
            "note": "quality results are not compared because the reports are NOT_COMPARABLE",
        }
    return result
