"""A2 manifest and revision records: immutable audit files, atomic manifest.

The manifest is the only authoritative commit record for one
source/symbol/timeframe dataset. It is written last, so a reader either sees the
old complete manifest or the new complete manifest. Revision files are immutable
JSON and are referenced by the manifest; they are never used as the read path.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

from quant_runtime.data.contract import (
    Bar,
    BarEncodingError,
    Revision,
    bar_content_hex,
    bar_from_json_dict,
    iso_utc,
)
from quant_runtime.data.errors import DataError, DataErrorCode

MANIFEST_SCHEMA_VERSION = 1
REVISION_SCHEMA_VERSION = 1
STORE_NAME = "quant-platform"
BAR_SCHEMA_VERSION = 1
QUALITY_STATUSES = {
    "PASS",
    "PASS_WITH_WARNINGS",
    "INCOMPLETE",
    "INVALID",
    "UNKNOWN",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def now_utc_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def now_iso() -> str:
    return iso_utc(now_utc_ms())


def month_of(timestamp_ms: int) -> str:
    value = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
    return f"{value.year:04d}-{value.month:02d}"


def month_path(month: str, generation: int) -> str:
    year, _ = month.split("-", 1)
    return f"v1/{year}/{month}.g{generation:04d}.parquet"


def store_content_hash(months: Sequence["MonthEntry"]) -> str:
    """Cross-file logical identity; not a single file's dataset_content_hash."""
    digest = hashlib.sha256()
    for entry in sorted(months, key=lambda item: item.month):
        digest.update(f"{entry.month}:{entry.content_hash}\n".encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _invalid(message: str, **details: object) -> DataError:
    return DataError(DataErrorCode.MANIFEST_INVALID, message, details=dict(details))


def _require(mapping: Mapping[str, Any], keys: Iterable[str], where: str) -> None:
    if not isinstance(mapping, Mapping):
        raise _invalid(f"{where} must be an object")
    missing = [key for key in keys if key not in mapping]
    if missing:
        raise _invalid(f"{where} is missing required fields: {', '.join(missing)}")


def _as_str(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise _invalid(f"{field} must be a non-empty string")
    return value


def _as_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} must be an integer")
    return int(value)


def _as_sha(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.match(value):
        raise _invalid(f"{field} must be 64 lowercase hex characters")
    return value


def _as_content_hash(value: object, field: str) -> str:
    if not isinstance(value, str) or not _CONTENT_HASH_RE.match(value):
        raise _invalid(f"{field} must be sha256:<64 lowercase hex>")
    return value


def _as_optional_sha(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _as_sha(value, field)


def _as_optional_content_hash(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _as_content_hash(value, field)


def _safe_relative(value: object, field: str) -> str:
    text = _as_str(value, field)
    path = PurePosixPath(text.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise _invalid(f"{field} must be a safe relative POSIX path")
    return path.as_posix()


@dataclass(frozen=True, slots=True)
class MonthEntry:
    month: str
    path: str
    generation: int
    sha256: str
    bytes: int
    rows: int
    first_open_time_ms: int
    last_open_time_ms: int
    content_hash: str
    previous: dict[str, Any]
    revision: int
    written_at: str
    source_staging: dict[str, Any]
    quality: dict[str, Any]

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "MonthEntry":
        _require(
            payload,
            (
                "month",
                "path",
                "generation",
                "sha256",
                "bytes",
                "rows",
                "first_open_time_ms",
                "last_open_time_ms",
                "content_hash",
                "previous",
                "revision",
                "written_at",
                "source_staging",
                "quality",
            ),
            "month entry",
        )
        month = _as_str(payload["month"], "month")
        if not _MONTH_RE.match(month):
            raise _invalid("month must be YYYY-MM", month=month)
        path = _safe_relative(payload["path"], "month path")
        if not path.startswith("v1/"):
            raise _invalid("month path must be under v1/")
        generation = _as_int(payload["generation"], "month generation")
        if generation < 1:
            raise _invalid("month generation must be >= 1")
        rows = _as_int(payload["rows"], "month rows")
        if rows < 1:
            raise _invalid("committed month files must contain at least one row")
        first = _as_int(payload["first_open_time_ms"], "month first_open_time_ms")
        last = _as_int(payload["last_open_time_ms"], "month last_open_time_ms")
        if first > last:
            raise _invalid("month first_open_time_ms must not exceed last_open_time_ms")
        previous = payload["previous"]
        if not isinstance(previous, Mapping):
            raise _invalid("month previous must be an object")
        _require(previous, ("generation", "path", "sha256", "content_hash"), "month previous")
        previous_generation = _as_int(previous["generation"], "previous generation")
        if previous_generation < 0:
            raise _invalid("previous generation must be >= 0")
        previous_path = (
            None
            if previous["path"] is None
            else _safe_relative(previous["path"], "previous path")
        )
        previous_sha = _as_optional_sha(previous["sha256"], "previous sha256")
        previous_hash = _as_optional_content_hash(
            previous["content_hash"], "previous content_hash"
        )
        if previous_generation == 0:
            if previous_path is not None or previous_sha is not None or previous_hash is not None:
                raise _invalid("generation 0 previous entry must be all null")
        elif previous_path is None or previous_sha is None or previous_hash is None:
            raise _invalid("previous entry for generation > 0 must have path, sha and hash")
        revision = _as_int(payload["revision"], "month revision")
        if revision < 0:
            raise _invalid("month revision must be >= 0")
        staging = payload["source_staging"]
        if not isinstance(staging, Mapping):
            raise _invalid("source_staging must be an object")
        _require(staging, ("path", "content_hash", "bars"), "source_staging")
        staging_path = _safe_relative(staging["path"], "source_staging path")
        staging_hash = _as_content_hash(
            staging["content_hash"], "source_staging content_hash"
        )
        staging_bars = _as_int(staging["bars"], "source_staging bars")
        if staging_bars < 0:
            raise _invalid("source_staging bars must be >= 0")
        quality = payload["quality"]
        if not isinstance(quality, Mapping):
            raise _invalid("quality must be an object")
        _require(
            quality,
            (
                "status",
                "errors",
                "warnings",
                "gaps",
                "unexplained_gaps",
                "minute_completeness",
                "flags",
            ),
            "quality",
        )
        status = _as_str(quality["status"], "quality status")
        if status not in QUALITY_STATUSES:
            raise _invalid(f"unknown quality status {status!r}")
        flags = quality["flags"]
        if not isinstance(flags, list) or any(not isinstance(item, str) for item in flags):
            raise _invalid("quality flags must be a list of strings")
        return cls(
            month=month,
            path=path,
            generation=generation,
            sha256=_as_sha(payload["sha256"], "month sha256"),
            bytes=_as_int(payload["bytes"], "month bytes"),
            rows=rows,
            first_open_time_ms=first,
            last_open_time_ms=last,
            content_hash=_as_content_hash(payload["content_hash"], "month content_hash"),
            previous={
                "generation": previous_generation,
                "path": previous_path,
                "sha256": previous_sha,
                "content_hash": previous_hash,
            },
            revision=revision,
            written_at=_as_str(payload["written_at"], "month written_at"),
            source_staging={
                "path": staging_path,
                "content_hash": staging_hash,
                "bars": staging_bars,
            },
            quality={
                "status": status,
                "errors": _as_int(quality["errors"], "quality errors"),
                "warnings": _as_int(quality["warnings"], "quality warnings"),
                "gaps": _as_int(quality["gaps"], "quality gaps"),
                "unexplained_gaps": _as_int(
                    quality["unexplained_gaps"], "quality unexplained_gaps"
                ),
                "minute_completeness": _as_str(
                    quality["minute_completeness"], "quality minute_completeness"
                ),
                "flags": list(flags),
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "path": self.path,
            "generation": self.generation,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "rows": self.rows,
            "first_open_time_ms": self.first_open_time_ms,
            "last_open_time_ms": self.last_open_time_ms,
            "content_hash": self.content_hash,
            "previous": dict(self.previous),
            "revision": self.revision,
            "written_at": self.written_at,
            "source_staging": dict(self.source_staging),
            "quality": {**self.quality, "flags": list(self.quality.get("flags", []))},
        }


@dataclass(frozen=True, slots=True)
class RevisionRef:
    revision_id: str
    path: str
    sha256: str
    entries: int
    committed_at: str

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "RevisionRef":
        _require(
            payload,
            ("revision_id", "path", "sha256", "entries", "committed_at"),
            "revision reference",
        )
        revision_id = _as_str(payload["revision_id"], "revision_id")
        if "/" in revision_id or "\\" in revision_id or revision_id in {".", ".."}:
            raise _invalid("revision_id must not contain path separators")
        path = _safe_relative(payload["path"], "revision path")
        if not path.startswith("revisions/"):
            raise _invalid("revision path must be under revisions/")
        entries = _as_int(payload["entries"], "revision entries")
        if entries < 1:
            raise _invalid("revision entries must be >= 1")
        return cls(
            revision_id=revision_id,
            path=path,
            sha256=_as_sha(payload["sha256"], "revision sha256"),
            entries=entries,
            committed_at=_as_str(payload["committed_at"], "revision committed_at"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "path": self.path,
            "sha256": self.sha256,
            "entries": self.entries,
            "committed_at": self.committed_at,
        }


@dataclass(frozen=True, slots=True)
class Manifest:
    manifest_schema_version: int
    store: str
    source: str
    symbol: str
    timeframe: str
    schema_version: int
    manifest_revision: int
    created_at: str
    last_committed_at: str
    last_command: str
    provenance: dict[str, Any]
    writer: dict[str, Any]
    months: tuple[MonthEntry, ...]
    revision_files: tuple[RevisionRef, ...]
    totals: dict[str, Any]
    # Compatibility fields required by the A2-1 task book. They mirror totals and
    # months so a simple consumer does not need to understand nested structure.
    bar_schema_version: int = BAR_SCHEMA_VERSION
    generation: int = 0
    files: tuple[str, ...] = ()
    rows_total: int = 0
    first_timestamp: int | None = None
    last_timestamp: int | None = None
    content_hash: str | None = None
    file_sha256: dict[str, str] | None = None
    file_bytes: int = 0
    revision_refs: tuple[str, ...] = ()
    quality_status: str = "UNKNOWN"
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        months = [entry.to_dict() for entry in self.months]
        return {
            "manifest_schema_version": self.manifest_schema_version,
            "store": self.store,
            "source": self.source,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "schema_version": self.schema_version,
            "bar_schema_version": self.bar_schema_version,
            "manifest_revision": self.manifest_revision,
            "generation": self.generation,
            "created_at": self.created_at,
            "last_committed_at": self.last_committed_at,
            "last_command": self.last_command,
            "provenance": dict(self.provenance),
            "writer": dict(self.writer),
            "months": months,
            "files": list(self.files),
            "revision_files": [item.to_dict() for item in self.revision_files],
            "revision_refs": list(self.revision_refs),
            "rows_total": self.rows_total,
            "first_timestamp": self.first_timestamp,
            "last_timestamp": self.last_timestamp,
            "content_hash": self.content_hash,
            "file_sha256": dict(self.file_sha256 or {}),
            "file_bytes": self.file_bytes,
            "quality_status": self.quality_status,
            "updated_at": self.updated_at,
            "totals": {
                "months": self.totals["months"],
                "rows": self.totals["rows"],
                "first_open_time_ms": self.totals["first_open_time_ms"],
                "last_open_time_ms": self.totals["last_open_time_ms"],
                "bytes": self.totals["bytes"],
                "store_content_hash": self.totals["store_content_hash"],
            },
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "Manifest":
        _require(
            payload,
            (
                "manifest_schema_version",
                "store",
                "source",
                "symbol",
                "timeframe",
                "schema_version",
                "manifest_revision",
                "created_at",
                "last_committed_at",
                "last_command",
                "provenance",
                "writer",
                "months",
                "revision_files",
                "totals",
            ),
            "manifest",
        )
        if _as_int(payload["manifest_schema_version"], "manifest_schema_version") != 1:
            raise _invalid("unsupported manifest_schema_version")
        if _as_str(payload["store"], "store") != STORE_NAME:
            raise _invalid("unexpected store name")
        if _as_int(payload["schema_version"], "schema_version") != BAR_SCHEMA_VERSION:
            raise _invalid("unsupported manifest schema_version")
        provenance = payload["provenance"]
        if not isinstance(provenance, Mapping):
            raise _invalid("provenance must be an object")
        if provenance.get("status") != "unverified":
            raise _invalid("A2-1 provenance.status must be unverified")
        writer = payload["writer"]
        if not isinstance(writer, Mapping):
            raise _invalid("writer must be an object")
        months_payload = payload["months"]
        if not isinstance(months_payload, list):
            raise _invalid("months must be a list")
        months = tuple(MonthEntry.from_dict(item) for item in months_payload)
        if len({item.month for item in months}) != len(months):
            raise _invalid("manifest contains duplicate months")
        revisions_payload = payload["revision_files"]
        if not isinstance(revisions_payload, list):
            raise _invalid("revision_files must be a list")
        revisions = tuple(RevisionRef.from_dict(item) for item in revisions_payload)
        if len({item.revision_id for item in revisions}) != len(revisions):
            raise _invalid("manifest contains duplicate revision ids")
        totals = payload["totals"]
        if not isinstance(totals, Mapping):
            raise _invalid("totals must be an object")
        _require(
            totals,
            (
                "months",
                "rows",
                "first_open_time_ms",
                "last_open_time_ms",
                "bytes",
                "store_content_hash",
            ),
            "totals",
        )
        totals_value = {
            "months": _as_int(totals["months"], "totals months"),
            "rows": _as_int(totals["rows"], "totals rows"),
            "first_open_time_ms": _as_int(
                totals["first_open_time_ms"], "totals first_open_time_ms"
            ),
            "last_open_time_ms": _as_int(
                totals["last_open_time_ms"], "totals last_open_time_ms"
            ),
            "bytes": _as_int(totals["bytes"], "totals bytes"),
            "store_content_hash": _as_content_hash(
                totals["store_content_hash"], "totals store_content_hash"
            ),
        }
        if months:
            computed_rows = sum(item.rows for item in months)
            computed_first: int | None = min(item.first_open_time_ms for item in months)
            computed_last: int | None = max(item.last_open_time_ms for item in months)
            computed_bytes = sum(item.bytes for item in months)
            computed_generation = max(item.generation for item in months)
        else:
            computed_rows = 0
            computed_first = None
            computed_last = None
            computed_bytes = 0
            computed_generation = 0
        computed_hash = store_content_hash(months)
        last_committed_at = _as_str(
            payload["last_committed_at"], "last_committed_at"
        )
        manifest = cls(
            manifest_schema_version=1,
            store=STORE_NAME,
            source=_as_str(payload["source"], "source"),
            symbol=_as_str(payload["symbol"], "symbol"),
            timeframe=_as_str(payload["timeframe"], "timeframe"),
            schema_version=BAR_SCHEMA_VERSION,
            manifest_revision=_as_int(payload["manifest_revision"], "manifest_revision"),
            created_at=_as_str(payload["created_at"], "created_at"),
            last_committed_at=last_committed_at,
            last_command=_as_str(payload["last_command"], "last_command"),
            provenance={"status": "unverified"},
            writer=dict(writer),
            months=months,
            revision_files=revisions,
            totals=totals_value,
            generation=computed_generation,
            files=tuple(item.path for item in months),
            rows_total=computed_rows,
            first_timestamp=computed_first,
            last_timestamp=computed_last,
            content_hash=computed_hash,
            file_sha256={item.path: item.sha256 for item in months},
            file_bytes=computed_bytes,
            revision_refs=tuple(item.revision_id for item in revisions),
            quality_status="UNKNOWN",
            updated_at=last_committed_at,
        )
        manifest.validate_consistency()
        return manifest

    def validate_consistency(self) -> None:
        if self.manifest_revision < 1:
            raise _invalid("manifest_revision must be >= 1")
        if self.months:
            rows = sum(item.rows for item in self.months)
            first = min(item.first_open_time_ms for item in self.months)
            last = max(item.last_open_time_ms for item in self.months)
            byte_total = sum(item.bytes for item in self.months)
            hash_value = store_content_hash(self.months)
        else:
            rows = 0
            first = 0
            last = 0
            byte_total = 0
            hash_value = "sha256:" + hashlib.sha256(b"").hexdigest()
        if self.totals["months"] != len(self.months):
            raise _invalid("totals.months does not match months entries")
        if self.totals["rows"] != rows:
            raise _invalid("totals.rows does not match month rows")
        if self.totals["first_open_time_ms"] != first:
            raise _invalid("totals.first_open_time_ms does not match months")
        if self.totals["last_open_time_ms"] != last:
            raise _invalid("totals.last_open_time_ms does not match months")
        if self.totals["bytes"] != byte_total:
            raise _invalid("totals.bytes does not match month bytes")
        if self.totals["store_content_hash"] != hash_value:
            raise _invalid("totals.store_content_hash does not match months")
        expected_generation = max((item.generation for item in self.months), default=0)
        expected_files = tuple(item.path for item in self.months)
        expected_sha = {item.path: item.sha256 for item in self.months}
        expected_refs = tuple(item.revision_id for item in self.revision_files)
        if self.generation != expected_generation:
            raise _invalid("generation alias does not match months")
        if self.files != expected_files:
            raise _invalid("files alias does not match months")
        if self.rows_total != rows:
            raise _invalid("rows_total alias does not match months")
        if self.first_timestamp != (first if self.months else None):
            raise _invalid("first_timestamp alias does not match months")
        if self.last_timestamp != (last if self.months else None):
            raise _invalid("last_timestamp alias does not match months")
        if self.content_hash != hash_value:
            raise _invalid("content_hash alias does not match months")
        if (self.file_sha256 or {}) != expected_sha:
            raise _invalid("file_sha256 alias does not match months")
        if self.file_bytes != byte_total:
            raise _invalid("file_bytes alias does not match months")
        if self.revision_refs != expected_refs:
            raise _invalid("revision_refs alias does not match revisions")
        if self.quality_status not in QUALITY_STATUSES:
            raise _invalid("quality_status alias is invalid")
        if self.updated_at != self.last_committed_at:
            raise _invalid("updated_at alias must equal last_committed_at")


def build_manifest(
    *,
    source: str,
    symbol: str,
    timeframe: str,
    months: Sequence[MonthEntry],
    revision_files: Sequence[RevisionRef],
    manifest_revision: int,
    created_at: str,
    last_command: str,
    writer: Mapping[str, Any],
) -> Manifest:
    ordered = tuple(sorted(months, key=lambda item: item.month))
    revisions = tuple(revision_files)
    committed_at = now_iso()
    if ordered:
        rows = sum(item.rows for item in ordered)
        first = min(item.first_open_time_ms for item in ordered)
        last = max(item.last_open_time_ms for item in ordered)
        byte_total = sum(item.bytes for item in ordered)
        hash_value = store_content_hash(ordered)
        generation = max(item.generation for item in ordered)
        first_alias: int | None = first
        last_alias: int | None = last
    else:
        rows = 0
        first = 0
        last = 0
        byte_total = 0
        hash_value = "sha256:" + hashlib.sha256(b"").hexdigest()
        generation = 0
        first_alias = None
        last_alias = None
    manifest = Manifest(
        manifest_schema_version=MANIFEST_SCHEMA_VERSION,
        store=STORE_NAME,
        source=source,
        symbol=symbol,
        timeframe=timeframe,
        schema_version=BAR_SCHEMA_VERSION,
        manifest_revision=manifest_revision,
        created_at=created_at,
        last_committed_at=committed_at,
        last_command=last_command,
        provenance={"status": "unverified"},
        writer=dict(writer),
        months=ordered,
        revision_files=revisions,
        totals={
            "months": len(ordered),
            "rows": rows,
            "first_open_time_ms": first,
            "last_open_time_ms": last,
            "bytes": byte_total,
            "store_content_hash": hash_value,
        },
        generation=generation,
        files=tuple(item.path for item in ordered),
        rows_total=rows,
        first_timestamp=first_alias,
        last_timestamp=last_alias,
        content_hash=hash_value,
        file_sha256={item.path: item.sha256 for item in ordered},
        file_bytes=byte_total,
        revision_refs=tuple(item.revision_id for item in revisions),
        quality_status="UNKNOWN",
        updated_at=committed_at,
    )
    manifest.validate_consistency()
    return manifest


def read_manifest_bytes(dataset_dir: Path, *, required: bool = False) -> bytes | None:
    """Read one committed manifest, preserving its exact bytes for audit hashes."""
    path = dataset_dir / "manifest.json"
    if not path.is_file():
        if required:
            raise _invalid("manifest.json is absent")
        return None
    try:
        return path.read_bytes()
    except OSError as exc:
        raise _invalid("manifest.json is not readable JSON", path="manifest.json") from exc


def _decode_manifest(raw: bytes, *, strict: bool) -> Manifest:
    try:
        text = raw.decode("utf-8")
        payload = parse_store_metadata(text) if strict else json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise _invalid("manifest.json is not readable JSON", path="manifest.json") from exc
    if not isinstance(payload, Mapping):
        raise _invalid("manifest.json root must be an object")
    return Manifest.from_dict(payload)


def parse_manifest_bytes(raw: bytes) -> Manifest:
    """Validate the exact snapshot used for quality and integrity checks."""
    manifest = _decode_manifest(raw, strict=True)
    if not manifest.months and manifest.revision_files:
        raise _invalid("empty Store cannot have revisions")
    return manifest


def read_manifest(
    dataset_dir: Path, *, required: bool = False, strict: bool = False
) -> Manifest | None:
    raw = read_manifest_bytes(dataset_dir, required=required)
    if raw is None:
        return None
    if strict:
        return parse_manifest_bytes(raw)
    # Preserve the original import and maintenance decisions. Treating an
    # existing manifest as corrupt here can make a temporary one promotable.
    return _decode_manifest(raw, strict=False)


def write_manifest_atomic(dataset_dir: Path, manifest: Manifest) -> Path:
    """Writes the commit point last; any earlier failure leaves the old file."""
    target = dataset_dir / "manifest.json"
    temp = dataset_dir / f"manifest.json.tmp.{os.getpid()}"
    payload = (
        json.dumps(manifest.to_dict(), indent=2, ensure_ascii=True, allow_nan=False)
        + "\n"
    )
    try:
        dataset_dir.mkdir(parents=True, exist_ok=True)
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "manifest atomic replace failed; old manifest is still authoritative",
            details={"path": "manifest.json"},
        ) from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return target


def revision_payload(
    *,
    revision_id: str,
    source: str,
    symbol: str,
    timeframe: str,
    committed_at: str,
    command: str,
    staging_path: str,
    staging_content_hash: str,
    staging_bars: int,
    revisions: Sequence[Revision],
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for revision in revisions:
        previous = revision.previous.to_json_dict()
        current = revision.current.to_json_dict()
        entries.append(
            {
                "key": list(revision.key),
                "timestamp": revision.key[3],
                "changed_fields": list(revision.fields),
                "fields": list(revision.fields),
                "previous_ingest_time": iso_utc(revision.previous_ingest_time),
                "new_ingest_time": iso_utc(revision.current.ingest_time),
                "old_logical_hash": revision.previous_hash,
                "new_logical_hash": revision.new_hash,
                "previous_hash": revision.previous_hash,
                "new_hash": revision.new_hash,
                "old_bar": previous,
                "new_bar": current,
                "previous": previous,
                "new": current,
            }
        )
    return {
        "revision_schema_version": REVISION_SCHEMA_VERSION,
        "revision_id": revision_id,
        "source": source,
        "symbol": symbol,
        "timeframe": timeframe,
        "committed_at": committed_at,
        "command": command,
        "staging": {
            "path": staging_path,
            "content_hash": staging_content_hash,
            "bars": staging_bars,
        },
        "entries": entries,
    }


def write_revision_atomic(
    revisions_dir: Path,
    revision_id: str,
    payload: Mapping[str, Any],
) -> Path:
    """Writes an immutable revision JSON; refuses to overwrite an existing id."""
    revisions_dir.mkdir(parents=True, exist_ok=True)
    target = revisions_dir / f"{revision_id}.json"
    temp = revisions_dir / f"{revision_id}.json.tmp.{os.getpid()}"
    if target.exists():
        raise DataError(
            DataErrorCode.STORE_IO,
            "revision id already exists; refusing to overwrite immutable history",
            details={"revision_id": revision_id},
        )
    text = json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "revision file atomic write failed",
            details={"revision_id": revision_id},
        ) from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return target


def parse_store_metadata(text: str) -> Any:
    """Reject ambiguous keys at every level of a Store metadata document."""
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    def invalid_constant(_: str) -> None:
        raise ValueError("invalid JSON constant")

    return json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant)


class StoreValueError(DataError):
    """A formerly coerced or unencodable value must not enable maintenance."""


def _validate_revision_fields(entry: Mapping[str, Any]) -> None:
    changed = entry["changed_fields"]
    if not isinstance(changed, list) or not changed or any(
        not isinstance(name, str) or not name.strip() for name in changed
    ):
        raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid revision changed_fields")

    # Some v1 audit records omit compatibility aliases. If present they must
    # describe the same change as the required fields.
    aliases = {
        "timestamp": entry["key"][3],
        "fields": changed,
        "previous_hash": entry["old_logical_hash"],
        "new_hash": entry["new_logical_hash"],
        "previous": entry["old_bar"],
        "new": entry["new_bar"],
        "previous_ingest_time": entry["old_bar"]["ingest_time"],
        "new_ingest_time": entry["new_bar"]["ingest_time"],
    }
    # Compare JSON representations so true and 1 cannot pass as equal even
    # inside a nested Bar. Object member order carries no meaning.
    copies = {name: entry[name] for name in aliases if name in entry}
    expected = {name: aliases[name] for name in copies}
    try:
        consistent = json.dumps(copies, sort_keys=True, allow_nan=False) == json.dumps(
            expected, sort_keys=True, allow_nan=False
        )
    except (ValueError, RecursionError):
        consistent = False
    if not consistent:
        raise DataError(DataErrorCode.FILE_INTEGRITY, "inconsistent revision fields")


def read_revision_file(
    path: Path,
    *,
    source: str,
    symbol: str,
    timeframe: str,
) -> dict[str, Any]:
    try:
        payload = parse_store_metadata(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "revision file is not readable JSON",
            details={"path": path.name},
        ) from exc
    if not isinstance(payload, Mapping):
        raise DataError(DataErrorCode.FILE_INTEGRITY, "revision root must be an object")
    _require(
        payload,
        (
            "revision_schema_version",
            "revision_id",
            "source",
            "symbol",
            "timeframe",
            "committed_at",
            "command",
            "staging",
            "entries",
        ),
        "revision",
    )
    if payload["revision_schema_version"] != REVISION_SCHEMA_VERSION:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY, "unsupported revision_schema_version"
        )
    if type(payload["revision_schema_version"]) is not int:
        raise StoreValueError(
            DataErrorCode.FILE_INTEGRITY, "revision_schema_version must be an integer"
        )
    if payload["source"] != source or payload["symbol"] != symbol or payload["timeframe"] != timeframe:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY, "revision dataset identity does not match manifest"
        )
    entries = payload["entries"]
    if not isinstance(entries, list) or not entries:
        raise DataError(DataErrorCode.FILE_INTEGRITY, "revision entries must be non-empty")
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise DataError(DataErrorCode.FILE_INTEGRITY, "revision entry must be an object")
        _require(
            entry,
            (
                "key",
                "changed_fields",
                "old_logical_hash",
                "new_logical_hash",
                "old_bar",
                "new_bar",
            ),
            "revision entry",
        )
        try:
            old_bar = bar_from_json_dict(entry["old_bar"])
            new_bar = bar_from_json_dict(entry["new_bar"])
        except BarEncodingError as exc:
            raise StoreValueError(
                DataErrorCode.FILE_INTEGRITY, f"invalid revision bar: {exc.message}"
            ) from exc
        except (DataError, TypeError, ValueError, KeyError) as exc:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY, "revision entry contains an invalid bar"
            ) from exc
        if old_bar.synthetic or new_bar.synthetic:
            raise StoreValueError(
                DataErrorCode.FILE_INTEGRITY, "authoritative revisions reject synthetic bars"
            )
        old_hash = _as_content_hash(entry["old_logical_hash"], "old_logical_hash")
        new_hash = _as_content_hash(entry["new_logical_hash"], "new_logical_hash")
        if bar_content_hex(old_bar) != old_hash or bar_content_hex(new_bar) != new_hash:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY, "revision entry hash does not match bar content"
            )
        expected_key = (source, symbol, timeframe, old_bar.timestamp)
        if old_bar.key != expected_key or new_bar.key != expected_key:
            raise DataError(DataErrorCode.FILE_INTEGRITY, "revision bar keys do not match dataset")
        key = entry["key"]
        if key != list(expected_key) or type(key[3]) is not int:
            raise DataError(DataErrorCode.FILE_INTEGRITY, "revision entry key is malformed")
        _validate_revision_fields(entry)
    return dict(payload)
