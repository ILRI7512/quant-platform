"""Read-only comparison of a historical quality report and current Store inputs."""

from __future__ import annotations

import hashlib
import re
import struct
from collections import defaultdict, deque
from dataclasses import replace
from typing import Any

from .calendar import (
    CALENDAR_STATUS_PROVISIONAL,
    CALENDAR_STATUS_UNAVAILABLE,
    CALENDAR_STATUS_VERIFIED,
    TradingCalendar,
    unavailable_calendar,
)
from .contract import SOURCE, SUPPORTED_SYMBOL
from .errors import DataError, DataErrorCode
from .quality import QUALITY_RULE_VERSION, _dataset_payload, resolve_cross_pairs
from .quality_reports import _CONTENT_HASH_RE, _cross_inputs, get_quality_report
from .store import StorePaths, validate_manifest_files
from .store_manifest import parse_manifest_bytes
from .timeframes import TIMEFRAME_ORDER

_IDENTITY = ("source", "symbol", "timeframe")
_PRIMARY = (
    "generation", "manifest_revision", "manifest_hash", "store_content_hash",
    "months", "files", "revision_files",
)
_MONTH_FIELDS = ("month", "path", "sha256", "bytes", "rows")
_REVISION_FIELDS = ("revision_id", "path", "sha256", "entries")
_FILE_FIELDS = (*_MONTH_FIELDS, "generation", "first_open_time", "last_open_time")
_AUX_FIELDS = ("generation", "manifest_hash", "store_content_hash")
_CALENDAR_FIELDS = (
    "calendar_version", "verification_status", "instrument",
    "effective_from", "effective_to", "file_sha256",
)


def _identity(paths: StorePaths) -> dict[str, str]:
    if (
        paths.source != SOURCE or paths.symbol != SUPPORTED_SYMBOL
        or paths.timeframe not in TIMEFRAME_ORDER
    ):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "unsupported Store identity")
    return {"source": paths.source, "symbol": paths.symbol, "timeframe": paths.timeframe}


def read_evidence(paths: StorePaths) -> dict[str, Any] | None:
    """Validate one manifest snapshot and return its evidence without retaining bars."""
    identity = _identity(paths)
    try:
        raw = paths.manifest_path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DataError(DataErrorCode.STORE_IO, "cannot read Store manifest") from exc

    manifest = parse_manifest_bytes(raw)
    if any(getattr(manifest, key) != value for key, value in identity.items()):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "manifest identity mismatch")

    files = []
    if manifest.months:
        try:
            dataset = validate_manifest_files(paths, manifest)
            files = _dataset_payload(dataset, paths)["files"]
        except DataError as exc:
            # Row-level validation uses the staging error taxonomy. A bad
            # committed row is an integrity failure in the read-only Store.
            if exc.code not in (DataErrorCode.INVALID_BAR, DataErrorCode.SCHEMA_MISMATCH):
                raise
            raise DataError(DataErrorCode.FILE_INTEGRITY, exc.message) from exc
        except OSError as exc:
            raise DataError(DataErrorCode.STORE_IO, "cannot read Store files") from exc
        except (TypeError, ValueError, OverflowError, RecursionError, struct.error) as exc:
            raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid Store file") from exc
    elif manifest.revision_files:
        raise DataError(
            DataErrorCode.MANIFEST_INVALID, "empty Store cannot have revisions"
        )

    return {
        **identity,
        "generation": manifest.generation,
        "manifest_revision": manifest.manifest_revision,
        "manifest_hash": hashlib.sha256(raw).hexdigest(),
        "store_content_hash": manifest.content_hash,
        "months": [{key: item[key] for key in _MONTH_FIELDS} for item in files],
        "revision_files": [
            {key: getattr(ref, key) for key in _REVISION_FIELDS}
            for ref in manifest.revision_files
        ],
        "files": files,
    }


def _complete_references(entries: Any, fields: tuple[str, ...]) -> bool:
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid file evidence")
    complete = True
    for item in entries:
        for field in fields:
            expected = int if field in ("bytes", "rows", "generation", "entries") else str
            if item.get(field) is None:
                complete = False
            elif type(item[field]) is not expected or (
                field in ("rows", "generation") and item[field] < 1
            ):
                raise DataError(
                    DataErrorCode.QUALITY_REPORT_INVALID, f"invalid file evidence {field}"
                )
    return complete


def _check_monthly_evidence(
    dataset: dict[str, Any], recorded: dict[str, Any], incomplete: set[str],
) -> None:
    """Cross-check available fields without filling gaps in the returned evidence."""
    names = dataset.get("months")
    if names is None:
        incomplete.add("dataset.months")
    elif not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid dataset months")

    # Each list describes the same ordered months. An absent list is unknown.
    lists = [value for value in (recorded["months"], recorded["files"]) if value is not None]
    if names is not None:
        lists.append([{"month": name} for name in names])
    if not lists:
        return
    if len({len(items) for items in lists}) != 1:
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "inconsistent month counts")
    rows = []
    last_month = ""
    for entries in zip(*lists, strict=True):
        known = {}
        for entry in entries:
            if _known_change(known, entry, _MONTH_FIELDS):
                raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "inconsistent monthly file")
            known.update({key: entry[key] for key in _MONTH_FIELDS if entry.get(key) is not None})
        month = known.get("month")
        if month is not None:
            if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month) or month <= last_month:
                raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid dataset month")
            last_month = month
        rows.append(known.get("rows"))
    if not rows:
        return
    files = recorded["files"]
    generations = [item.get("generation") for item in files] if files else [None]
    # Every committed month has at least one row and generation >= 1.
    # Partial lists establish lower bounds without inventing recorded values.
    for key, values, aggregate in (
        ("rows_total", rows, sum), ("generation", generations, max),
    ):
        total = dataset.get(key)
        if total is None:
            incomplete.add(f"dataset.{key}")
            continue
        minimum = aggregate(1 if value is None else value for value in values)
        if type(total) is not int or total < minimum or (None not in values and total != minimum):
            raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, f"inconsistent dataset {key}")
    if not files:
        return
    for key, expected in (
        ("first_timestamp", files[0].get("first_open_time")),
        ("last_timestamp", files[-1].get("last_open_time")),
    ):
        if dataset.get(key) is None:
            incomplete.add(f"dataset.{key}")
        elif expected is not None and dataset[key] != expected:
            raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, f"inconsistent dataset {key}")


def _recorded_primary(record: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    # get_quality_report has verified the fingerprint against the report.
    # The dataset file list and manifest revision are outside that input hash.
    fingerprint = record["fingerprint"]["input"]
    quality = record["quality_report"]
    dataset = quality.get("dataset") or {}
    inputs = quality["inputs"]
    recorded = {
        **{key: fingerprint[key] for key in _IDENTITY},
        "generation": fingerprint["generation"],
        "manifest_revision": dataset.get("manifest_revision"),
        "manifest_hash": fingerprint["manifest_hash"],
        "store_content_hash": fingerprint["store_content_hash"],
        "months": inputs.get("months"),
        "revision_files": inputs.get("revision_files"),
        "files": dataset.get("files"),
    }

    incomplete = {key for key in _PRIMARY if recorded[key] is None}
    for digest in (recorded["store_content_hash"], dataset.get("store_content_hash")):
        if digest is not None and (
            not isinstance(digest, str) or not _CONTENT_HASH_RE.fullmatch(digest)
        ):
            raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid store_content_hash")
    for key in (*_IDENTITY, "store_content_hash"):
        if dataset.get(key) is None:
            incomplete.add(f"dataset.{key}")
        elif recorded[key] is not None and dataset[key] != recorded[key]:
            raise DataError(
                DataErrorCode.QUALITY_REPORT_INVALID, f"inconsistent dataset {key}"
            )
    revision = recorded["manifest_revision"]
    if revision is not None and (type(revision) is not int or revision < 1):
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid manifest_revision")
    for key, fields in (
        ("months", _MONTH_FIELDS),
        ("files", _FILE_FIELDS),
        ("revision_files", _REVISION_FIELDS),
    ):
        entries = recorded[key]
        if entries is None or not _complete_references(entries, fields):
            incomplete.add(key)
        elif not entries and (key != "revision_files" or not dataset):
            incomplete.add(key)
    _check_monthly_evidence(dataset, recorded, incomplete)
    return recorded, incomplete


def _reason_order(reason: str) -> int:
    # Keep the domain order stable across both changed and missing evidence.
    for index, prefix in enumerate(
        ("effective_cross_checks_", "auxiliary_", "calendar_", "quality_engine_"), 1
    ):
        if reason.startswith(prefix):
            return index
    return 0


def _validate_cross_inputs(paths: StorePaths, record: dict[str, Any]) -> None:
    """Limit historical options and checks to known timeframes before Store I/O."""
    options = record["fingerprint"]["input"]["quality_options"]
    try:
        resolve_cross_pairs(
            paths.timeframe, options["cross_timeframes"], options["auto_cross"], m1_available=False,
        )
    except DataError as exc:
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid cross options") from exc
    cross = record["quality_report"].get("cross_timeframe")
    if cross is not None:
        for check in cross["reports"]:
            target = check["target_timeframe"]
            reference = check["reference_timeframe"]
            if (
                target not in TIMEFRAME_ORDER or reference not in TIMEFRAME_ORDER
                or TIMEFRAME_ORDER.index(target) <= TIMEFRAME_ORDER.index(reference)
                or (paths.timeframe != "M1" and target != paths.timeframe)
            ):
                raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "invalid cross pair")


def _current_cross_inputs(
    paths: StorePaths, options: dict[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    # An automatic M1 probe is itself the M1 snapshot. Do not test existence
    # separately or read the same manifest again for a repeated check.
    cache: dict[str, dict[str, Any]] = {}

    def snapshot(timeframe: str) -> dict[str, Any]:
        if timeframe not in cache:
            evidence = read_evidence(replace(paths, timeframe=timeframe)) or {}
            cache[timeframe] = {
                "timeframe": timeframe, **{key: evidence.get(key) for key in _AUX_FIELDS}
            }
        return cache[timeframe]

    requested = options["cross_timeframes"]
    auto = options["auto_cross"]
    m1_available = (
        paths.timeframe != "M1"
        and auto
        and not any(name.strip() for name in requested)
        and snapshot("M1")["manifest_hash"] is not None
    )
    pairs = resolve_cross_pairs(paths.timeframe, requested, auto, m1_available=m1_available)
    checks = []
    auxiliary = []
    for target, reference in pairs:
        checks.append({"target_timeframe": target, "reference_timeframe": reference})
        auxiliary.append(snapshot(reference if target == paths.timeframe else target))
    return checks, auxiliary


def _known_change(
    before: dict[str, Any], after: dict[str, Any], fields: tuple[str, ...],
) -> bool:
    """Missing fields do not erase differences between other known values."""
    return any(
        before.get(key) is not None and after.get(key) is not None and before[key] != after[key]
        for key in fields
    )


def _compare_cross_inputs(
    paths: StorePaths,
    record: dict[str, Any],
    recorded: dict[str, Any],
    observed: dict[str, Any],
    changed: list[str],
    missing: list[str],
) -> None:
    checks, previous = _cross_inputs(record["quality_report"])
    recorded["effective_cross_checks"] = checks
    recorded["auxiliary_inputs"] = previous
    if not observed["generation"] or (not recorded["generation"] and not checks):
        # Do not infer checks for an absent primary. Previously executed
        # checks remain evidence even if the historical generation is missing.
        observed["effective_cross_checks"] = None
        observed["auxiliary_inputs"] = None
        return

    options = record["fingerprint"]["input"]["quality_options"]
    current_checks, current = _current_cross_inputs(paths, options)
    observed["effective_cross_checks"] = current_checks
    observed["auxiliary_inputs"] = current
    if checks != current_checks:
        changed.append("effective_cross_checks_changed")
    if previous is None or any(not item["generation"] for item in current):
        missing.append("auxiliary_inputs_unavailable")
    if previous is None:
        return
    # A fixed primary and each validated auxiliary identify one pair.
    # Compare common checks in occurrence order, even if selection changed.
    history: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    for item in previous:
        history[item["timeframe"]].append(item)
    for after in current:
        backlog = history[after["timeframe"]]
        if not backlog:
            continue
        before = backlog.popleft()
        if not before["generation"]:
            missing.append("auxiliary_inputs_unavailable")
        if _known_change(before, after, _AUX_FIELDS):
            changed.append("auxiliary_inputs_changed")


def _calendar_complete(summary: dict[str, Any]) -> bool:
    if not all(key in summary for key in _CALENDAR_FIELDS):
        return False
    if not summary["instrument"] or not summary["calendar_version"]:
        return False
    status = summary["verification_status"]
    if status in (CALENDAR_STATUS_VERIFIED, CALENDAR_STATUS_PROVISIONAL):
        if not summary["effective_from"] or not summary["effective_to"]:
            return False
    return status == CALENDAR_STATUS_UNAVAILABLE or summary["file_sha256"] is not None


def _compare_context(
    paths: StorePaths,
    record: dict[str, Any],
    calendar: TradingCalendar | None,
    recorded: dict[str, Any],
    observed: dict[str, Any],
    changed: list[str],
    missing: list[str],
) -> None:
    _compare_cross_inputs(paths, record, recorded, observed, changed, missing)

    quality = record["quality_report"]
    before = quality["calendar"]
    after = (calendar if calendar is not None else unavailable_calendar()).to_dict()
    recorded["calendar"] = {key: before.get(key) for key in _CALENDAR_FIELDS}
    observed["calendar"] = {key: after[key] for key in _CALENDAR_FIELDS}
    if (
        before.get("file_sha256") is not None and record["calendar_sha256"] is not None
        and before["file_sha256"] != record["calendar_sha256"]
    ):
        raise DataError(DataErrorCode.QUALITY_REPORT_INVALID, "inconsistent calendar SHA-256")
    if (
        not _calendar_complete(before) or not _calendar_complete(after)
        or "calendar_sha256" not in quality["inputs"]
        or before["file_sha256"] != record["calendar_sha256"]
        or (before["file_sha256"] is not None and after["file_sha256"] is None)
    ):
        missing.append("calendar_evidence_missing")
        # The no-file placeholder cannot establish that a supplied file changed.
        if after["file_sha256"] is not None and (
            _known_change(before, after, _CALENDAR_FIELDS)
            or record["calendar_sha256"] not in (None, after["file_sha256"])
        ):
            changed.append("calendar_changed")
    elif recorded["calendar"] != observed["calendar"]:
        changed.append("calendar_changed")

    recorded["quality_engine_version"] = record["quality_engine_version"]
    observed["quality_engine_version"] = QUALITY_RULE_VERSION
    recorded["engine_version"] = quality.get("engine_version")
    observed["engine_version"] = QUALITY_RULE_VERSION
    if (
        record["quality_engine_version"] != QUALITY_RULE_VERSION
        or recorded["engine_version"] != QUALITY_RULE_VERSION
    ):
        changed.append("quality_engine_version_changed")


def check_quality_binding(
    paths: StorePaths,
    report_id: str,
    *,
    calendar: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Compare a verified history record with the snapshots captured by this call."""
    identity = _identity(paths)
    record = get_quality_report(paths.root, report_id)
    if any(record[key] != value for key, value in identity.items()):
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "report identity does not match the requested Store"
        )

    changed: list[str] = []
    missing: list[str] = []
    _validate_cross_inputs(paths, record)
    recorded, incomplete = _recorded_primary(record)
    if incomplete:
        missing.append("primary_evidence_missing")
    observed = read_evidence(paths)
    if observed is None:
        missing.append("primary_missing")
        observed = {**identity, **dict.fromkeys(_PRIMARY)}
    else:
        if observed["generation"] == 0:
            missing.append("primary_empty")
        dataset = record["quality_report"].get("dataset") or {}
        for key in _PRIMARY:
            before, after = recorded[key], observed[key]
            if key == "months" and dataset.get("months") is not None:
                # Month names remain independent evidence if either file list is absent.
                if dataset["months"] != [item["month"] for item in after]:
                    changed.append("months_changed")
                    continue
            if key == "store_content_hash" and before is None:
                # Independently recorded by the dataset even if inputs are partial.
                if dataset.get(key) not in (None, after):
                    changed.append("store_content_hash_changed")
                continue
            if key in incomplete:
                # A partial list retains its order, length and all known fields.
                # Only empty lists without a dataset are placeholders.
                if not isinstance(before, list) or (not before and not dataset):
                    continue
                if len(before) == len(after) and not any(
                    _known_change(old, new, tuple(new)) for old, new in zip(before, after)
                ):
                    continue
            if before != after:
                changed.append("months_changed" if key == "files" else f"{key}_changed")

    _compare_context(paths, record, calendar, recorded, observed, changed, missing)
    reasons = sorted(dict.fromkeys(changed + missing), key=_reason_order)
    state = "UNVERIFIABLE" if missing else "STALE" if changed else "MATCH"
    return {
        "report_id": record["report_id"],
        "report_valid": True,
        "reported_quality_status": record["quality_status"],
        "requested_range": record["requested_range"],
        "quality_binding": {
            "state": state,
            "reasons": reasons,
            "recorded": recorded,
            "observed": observed,
        },
    }
