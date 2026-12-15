"""A2-1 authoritative Parquet store, manifest commit and single-writer lock.

Python + pyarrow is the only writer. A generation file is complete before the
manifest points at it; the manifest is replaced last. The lock is per
source/symbol/timeframe and is never stolen automatically.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import socket
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator, Mapping, Sequence

from quant_runtime.data.contract import (
    SOURCE,
    SUPPORTED_SYMBOL,
    Bar,
    bar_content_hash,
    dataset_content_hash,
    is_bar_schema_version,
    merge_bars,
    strict_sorted_unique,
    validate_bar,
)
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.staging import StagingInspection, inspect_staging
from quant_runtime.data.store_manifest import (
    BAR_SCHEMA_VERSION,
    Manifest,
    MonthEntry,
    RevisionRef,
    StoreValueError,
    build_manifest,
    month_of,
    month_path,
    now_iso,
    parse_store_metadata,
    read_manifest,
    read_revision_file,
    revision_payload,
    sha256_file,
    store_content_hash,
    write_manifest_atomic,
    write_revision_atomic,
)
from quant_runtime.data.timeframes import TIMEFRAME_ORDER

try:  # pyarrow is the optional data extra; keep the CLI importable without it.
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:  # pragma: no cover - exercised only by the missing-extra test
    pa = None  # type: ignore[assignment]
    pq = None  # type: ignore[assignment]

PARQUET_SCHEMA_VERSION = 1
LOCK_NAME = ".write.lock"
WRITER_TOOL = "quant-runtime/0.1.0 (M4-A2 store)"


def require_pyarrow() -> None:
    if pa is None or pq is None:
        raise DataError(
            DataErrorCode.DATA_EXTRA_MISSING,
            "pyarrow is required for the authoritative store; install the data extra",
        )


def writer_info() -> dict[str, str]:
    require_pyarrow()
    return {
        "quant_runtime_version": "0.1.0",
        "pyarrow_version": str(pa.__version__),
        "python_version": sys.version.split()[0],
    }


@dataclass(frozen=True, slots=True)
class StorePaths:
    root: Path
    source: str = SOURCE
    symbol: str = SUPPORTED_SYMBOL
    timeframe: str = "M1"

    @property
    def dataset_dir(self) -> Path:
        return self.root / "market" / self.source / self.symbol / self.timeframe

    @property
    def manifest_path(self) -> Path:
        return self.dataset_dir / "manifest.json"

    @property
    def lock_path(self) -> Path:
        return self.dataset_dir / LOCK_NAME

    @property
    def revisions_dir(self) -> Path:
        return self.dataset_dir / "revisions"

    def file_path(self, relative: str) -> Path:
        candidate = (self.dataset_dir / relative).resolve()
        base = self.dataset_dir.resolve()
        if candidate != base and base not in candidate.parents:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "manifest path escapes the dataset directory",
                details={"path": relative},
            )
        return candidate


def parquet_schema() -> "pa.Schema":
    require_pyarrow()
    return pa.schema(
        [
            pa.field("schema_version", pa.uint16(), nullable=False),
            pa.field("source", pa.string(), nullable=False),
            pa.field("symbol", pa.string(), nullable=False),
            pa.field("timeframe", pa.string(), nullable=False),
            pa.field("timestamp", pa.timestamp("ms", tz="UTC"), nullable=False),
            pa.field("close_time", pa.timestamp("ms", tz="UTC"), nullable=False),
            pa.field("open", pa.float64(), nullable=False),
            pa.field("high", pa.float64(), nullable=False),
            pa.field("low", pa.float64(), nullable=False),
            pa.field("close", pa.float64(), nullable=False),
            pa.field("tick_volume", pa.int64(), nullable=False),
            pa.field("real_volume", pa.int64(), nullable=False),
            pa.field("spread_points", pa.int32(), nullable=True),
            pa.field("synthetic", pa.bool_(), nullable=False),
            pa.field("ingest_time", pa.timestamp("ms", tz="UTC"), nullable=False),
            pa.field("logical_hash", pa.binary(32), nullable=False),
        ]
    )


def _table_from_bars(bars: Sequence[Bar]) -> "pa.Table":
    require_pyarrow()
    schema = parquet_schema()
    arrays = [
        pa.array([bar.schema_version for bar in bars], type=pa.uint16()),
        pa.array([bar.source for bar in bars], type=pa.string()),
        pa.array([bar.symbol for bar in bars], type=pa.string()),
        pa.array([bar.timeframe for bar in bars], type=pa.string()),
        pa.array([bar.timestamp for bar in bars], type=pa.timestamp("ms", tz="UTC")),
        pa.array([bar.close_time for bar in bars], type=pa.timestamp("ms", tz="UTC")),
        pa.array([bar.open for bar in bars], type=pa.float64()),
        pa.array([bar.high for bar in bars], type=pa.float64()),
        pa.array([bar.low for bar in bars], type=pa.float64()),
        pa.array([bar.close for bar in bars], type=pa.float64()),
        pa.array([bar.tick_volume for bar in bars], type=pa.int64()),
        pa.array([bar.real_volume for bar in bars], type=pa.int64()),
        pa.array([bar.spread_points for bar in bars], type=pa.int32()),
        pa.array([bar.synthetic for bar in bars], type=pa.bool_()),
        pa.array([bar.ingest_time for bar in bars], type=pa.timestamp("ms", tz="UTC")),
        pa.array([bar_content_hash(bar) for bar in bars], type=pa.binary(32)),
    ]
    return pa.Table.from_arrays(arrays, schema=schema)


def _footer_metadata(
    *,
    source: str,
    symbol: str,
    timeframe: str,
    month: str,
    generation: int,
    rows: int,
    content_hash: str,
) -> dict[bytes, bytes]:
    require_pyarrow()
    return {
        b"quant.parquet_schema_version": str(PARQUET_SCHEMA_VERSION).encode(),
        b"quant.bar_schema_version": str(BAR_SCHEMA_VERSION).encode(),
        b"quant.source": source.encode(),
        b"quant.symbol": symbol.encode(),
        b"quant.timeframe": timeframe.encode(),
        b"quant.month": month.encode(),
        b"quant.generation": str(generation).encode(),
        b"quant.rows": str(rows).encode(),
        b"quant.content_hash": content_hash.encode(),
        b"quant.writer": f"quant-runtime 0.1.0 / pyarrow {pa.__version__}".encode(),
        b"quant.created_at": now_iso().encode(),
    }


@dataclass(frozen=True, slots=True)
class FileInfo:
    path: Path
    relative_path: str
    sha256: str
    bytes: int
    rows: int
    first_open_time_ms: int
    last_open_time_ms: int
    content_hash: str
    generation: int
    month: str


@dataclass(frozen=True, slots=True)
class ParquetRead:
    info: FileInfo
    bars: tuple[Bar, ...]
    metadata: dict[str, str]


def _ts_to_ms(value: object, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise DataError(DataErrorCode.FILE_INTEGRITY, f"{field} must be a UTC timestamp")
    if isinstance(value, int):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise DataError(DataErrorCode.FILE_INTEGRITY, f"{field} timestamp is naive")
        return int(round(value.timestamp() * 1000))
    raise DataError(DataErrorCode.FILE_INTEGRITY, f"{field} has an unexpected type")


def _metadata_text(metadata: Mapping[bytes, bytes], key: bytes) -> str:
    raw = metadata.get(key)
    if raw is None:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet footer is missing required quant metadata",
            details={"key": key.decode("ascii", errors="replace")},
        )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY, "parquet footer metadata is not UTF-8"
        ) from exc


def write_parquet_atomic(
    paths: StorePaths,
    *,
    relative_path: str,
    bars: Sequence[Bar],
    month: str,
    generation: int,
) -> FileInfo:
    """Writes a complete generation to a temp file, fsyncs, then publishes it."""
    require_pyarrow()
    if not bars:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "refusing to write an empty month generation"
        )
    target = paths.file_path(relative_path)
    if target.exists():
        raise DataError(
            DataErrorCode.STORE_IO,
            "generation path already exists; generations are immutable",
            details={"path": relative_path},
        )
    content_hash = dataset_content_hash(bars)
    table = _table_from_bars(bars).replace_schema_metadata(
        _footer_metadata(
            source=paths.source,
            symbol=paths.symbol,
            timeframe=paths.timeframe,
            month=month,
            generation=generation,
            rows=len(bars),
            content_hash=content_hash,
        )
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        pq.write_table(
            table,
            temp,
            compression="zstd",
            compression_level=3,
            row_group_size=65536,
            write_statistics=True,
            use_dictionary=True,
            data_page_version="1.0",
            write_page_index=False,
        )
        descriptor = os.open(temp, os.O_RDWR)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temp, target)
    except (OSError, ValueError, TypeError) as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "parquet generation write failed; manifest remains on the old file",
            details={"path": relative_path},
        ) from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    read = read_parquet_file(target, expected_month=month, expected_generation=generation)
    return FileInfo(
        path=target,
        relative_path=relative_path,
        sha256=read.info.sha256,
        bytes=read.info.bytes,
        rows=read.info.rows,
        first_open_time_ms=read.info.first_open_time_ms,
        last_open_time_ms=read.info.last_open_time_ms,
        content_hash=read.info.content_hash,
        generation=generation,
        month=month,
    )


def read_parquet_file(
    path: Path,
    *,
    expected_month: str | None = None,
    expected_generation: int | None = None,
    relative_path: str | None = None,
) -> ParquetRead:
    require_pyarrow()
    if not path.is_file():
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "manifest references a missing parquet file",
            details={"path": path.name},
        )
    try:
        table = pq.read_table(path)
    except Exception as exc:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet file is not readable",
            details={"path": path.name},
        ) from exc
    expected_schema = parquet_schema()
    actual_schema = table.schema.remove_metadata()
    if not actual_schema.equals(expected_schema):
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet schema does not exactly match the A2-1 schema",
            details={
                "path": path.name,
                "actual": str(actual_schema),
                "expected": str(expected_schema),
            },
        )
    raw_metadata = table.schema.metadata or {}
    metadata = {
        key.decode("utf-8", errors="replace"): value.decode("utf-8", errors="replace")
        for key, value in raw_metadata.items()
    }
    for key in (
        b"quant.parquet_schema_version",
        b"quant.bar_schema_version",
        b"quant.source",
        b"quant.symbol",
        b"quant.timeframe",
        b"quant.month",
        b"quant.generation",
        b"quant.rows",
        b"quant.content_hash",
        b"quant.writer",
        b"quant.created_at",
    ):
        _metadata_text(raw_metadata, key)
    if _metadata_text(raw_metadata, b"quant.parquet_schema_version") != str(
        PARQUET_SCHEMA_VERSION
    ):
        raise DataError(
            DataErrorCode.FILE_INTEGRITY, "unsupported parquet_schema_version"
        )
    if _metadata_text(raw_metadata, b"quant.bar_schema_version") != str(
        BAR_SCHEMA_VERSION
    ):
        raise DataError(DataErrorCode.FILE_INTEGRITY, "unsupported bar_schema_version")
    month = _metadata_text(raw_metadata, b"quant.month")
    if expected_month is not None and month != expected_month:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet month metadata does not match the manifest month",
            details={"expected": expected_month, "actual": month},
        )
    generation_text = _metadata_text(raw_metadata, b"quant.generation")
    try:
        generation = int(generation_text)
    except ValueError as exc:
        raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid generation metadata") from exc
    if expected_generation is not None and generation != expected_generation:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet generation metadata does not match the manifest",
            details={"expected": expected_generation, "actual": generation},
        )
    try:
        columns = [table.column(index).to_pylist() for index in range(table.num_columns)]
    except (OverflowError, ValueError) as exc:
        # Arrow's millisecond range is wider than Python datetime's range.
        raise StoreValueError(
            DataErrorCode.FILE_INTEGRITY, "parquet column cannot be decoded",
            details={"path": path.name},
        ) from exc
    names = [field.name for field in expected_schema]
    bars: list[Bar] = []
    for index in range(table.num_rows):
        row = {name: columns[column_index][index] for column_index, name in enumerate(names)}
        try:
            timestamp = _ts_to_ms(row["timestamp"], "timestamp")
            close_time = _ts_to_ms(row["close_time"], "close_time")
            ingest_time = _ts_to_ms(row["ingest_time"], "ingest_time")
            bar = Bar(
                schema_version=int(row["schema_version"]),
                source=str(row["source"]),
                symbol=str(row["symbol"]),
                timeframe=str(row["timeframe"]),
                timestamp=timestamp,
                close_time=close_time,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                tick_volume=int(row["tick_volume"]),
                real_volume=int(row["real_volume"]),
                spread_points=(
                    None if row["spread_points"] is None else int(row["spread_points"])
                ),
                synthetic=bool(row["synthetic"]),
                ingest_time=ingest_time,
            )
            validate_bar(bar)
            if bar.synthetic:
                raise DataError(
                    DataErrorCode.FILE_INTEGRITY,
                    "parquet contains a synthetic bar in the authoritative store",
                    details={"timestamp": timestamp},
                )
            logical = row["logical_hash"]
            if not isinstance(logical, (bytes, bytearray)) or bytes(
                logical
            ) != bar_content_hash(bar):
                raise DataError(
                    DataErrorCode.FILE_INTEGRITY,
                    "row logical_hash does not match A1 bar_content_hash",
                    details={"timestamp": timestamp},
                )
        except DataError:
            raise
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet row cannot be represented as an A1 Bar",
                details={"row": index},
            ) from exc
        bars.append(bar)
    if not bars:
        raise DataError(DataErrorCode.FILE_INTEGRITY, "parquet file has no rows")
    strict_sorted_unique(bars)
    content_hash = dataset_content_hash(bars)
    if _metadata_text(raw_metadata, b"quant.content_hash") != content_hash:
        raise DataError(
            DataErrorCode.FILE_INTEGRITY,
            "parquet footer content_hash does not match row content",
        )
    try:
        footer_rows = int(_metadata_text(raw_metadata, b"quant.rows"))
    except ValueError as exc:
        raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid footer row count") from exc
    if footer_rows != len(bars):
        raise DataError(
            DataErrorCode.FILE_INTEGRITY, "parquet footer row count does not match rows"
        )
    for key, value in (
        (b"quant.source", bars[0].source),
        (b"quant.symbol", bars[0].symbol),
        (b"quant.timeframe", bars[0].timeframe),
    ):
        if _metadata_text(raw_metadata, key) != str(value):
            raise DataError(
                DataErrorCode.FILE_INTEGRITY, "footer identity does not match rows"
            )
    first = bars[0].timestamp
    last = bars[-1].timestamp
    if expected_month is not None:
        try:
            in_month = month_of(first) == expected_month and month_of(last) == expected_month
        except (OSError, OverflowError, ValueError) as exc:
            raise StoreValueError(
                DataErrorCode.FILE_INTEGRITY, "parquet timestamp has no representable UTC month",
                details={"month": expected_month},
            ) from exc
        if not in_month:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet rows cross the declared monthly partition",
                details={"month": expected_month},
            )
    digest = sha256_file(path)
    size = path.stat().st_size
    info = FileInfo(
        path=path,
        relative_path=relative_path or path.name,
        sha256=digest,
        bytes=size,
        rows=len(bars),
        first_open_time_ms=first,
        last_open_time_ms=last,
        content_hash=content_hash,
        generation=generation,
        month=month,
    )
    return ParquetRead(info=info, bars=tuple(bars), metadata=metadata)


@dataclass(frozen=True, slots=True)
class ValidatedStore:
    manifest: Manifest
    bars_by_month: dict[str, tuple[Bar, ...]]
    files_by_month: dict[str, FileInfo]

    @property
    def bars(self) -> tuple[Bar, ...]:
        result: list[Bar] = []
        for month in sorted(self.bars_by_month):
            result.extend(self.bars_by_month[month])
        return tuple(result)


def validate_manifest_files(paths: StorePaths, manifest: Manifest) -> ValidatedStore:
    if manifest.source != paths.source or manifest.symbol != paths.symbol:
        raise DataError(
            DataErrorCode.MANIFEST_INVALID,
            "manifest identity does not match the requested dataset",
        )
    if manifest.timeframe != paths.timeframe:
        raise DataError(
            DataErrorCode.MANIFEST_INVALID,
            "manifest timeframe does not match the requested dataset",
        )
    if not manifest.months:
        raise DataError(
            DataErrorCode.MANIFEST_INVALID,
            "manifest has no committed months",
        )
    if list(manifest.months) != sorted(manifest.months, key=lambda item: item.month):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "manifest months are not sorted")
    bars_by_month: dict[str, tuple[Bar, ...]] = {}
    files_by_month: dict[str, FileInfo] = {}
    seen_keys: set[tuple[str, str, str, int]] = set()
    for entry in manifest.months:
        expected_path = month_path(entry.month, entry.generation)
        if entry.path != expected_path:
            raise DataError(
                DataErrorCode.MANIFEST_INVALID,
                "manifest month path does not follow the v1/<year>/<month>.g<NNNN> rule",
                details={"month": entry.month, "path": entry.path},
            )
        file_path = paths.file_path(entry.path)
        read = read_parquet_file(
            file_path,
            expected_month=entry.month,
            expected_generation=entry.generation,
            relative_path=entry.path,
        )
        info = read.info
        if info.sha256 != entry.sha256:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet file SHA256 does not match the manifest",
                details={"path": entry.path},
            )
        if info.bytes != entry.bytes:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet file size does not match the manifest",
                details={"path": entry.path},
            )
        if info.rows != entry.rows:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet row count does not match the manifest",
                details={"path": entry.path},
            )
        if (
            info.first_open_time_ms != entry.first_open_time_ms
            or info.last_open_time_ms != entry.last_open_time_ms
        ):
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet first/last timestamp does not match the manifest",
                details={"path": entry.path},
            )
        if info.content_hash != entry.content_hash:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "parquet content_hash does not match the manifest",
                details={"path": entry.path},
            )
        for bar in read.bars:
            if (
                bar.source != paths.source
                or bar.symbol != paths.symbol
                or bar.timeframe != paths.timeframe
            ):
                raise DataError(
                    DataErrorCode.FILE_INTEGRITY,
                    "parquet row identity does not match the dataset",
                    details={"path": entry.path},
                )
            if bar.key in seen_keys:
                raise DataError(
                    DataErrorCode.FILE_INTEGRITY,
                    "duplicate bar key across monthly files",
                    details={"timestamp": bar.timestamp},
                )
            seen_keys.add(bar.key)
        bars_by_month[entry.month] = read.bars
        files_by_month[entry.month] = info
    if len(bars_by_month) != len(manifest.months):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "duplicate month in manifest")
    totals = manifest.totals
    rows = sum(info.rows for info in files_by_month.values())
    first = min(info.first_open_time_ms for info in files_by_month.values())
    last = max(info.last_open_time_ms for info in files_by_month.values())
    if totals.get("rows") != rows or totals.get("first_open_time_ms") != first:
        raise DataError(DataErrorCode.MANIFEST_INVALID, "manifest totals do not match files")
    if totals.get("last_open_time_ms") != last:
        raise DataError(DataErrorCode.MANIFEST_INVALID, "manifest totals do not match files")
    if totals.get("bytes") != sum(info.bytes for info in files_by_month.values()):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "manifest totals do not match files")
    if store_content_hash(manifest.months) != totals.get("store_content_hash"):
        raise DataError(
            DataErrorCode.MANIFEST_INVALID, "store_content_hash does not match months"
        )
    for ref in manifest.revision_files:
        revision_path = paths.file_path(ref.path)
        if not revision_path.is_file():
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "manifest references a missing revision file",
                details={"path": ref.path},
            )
        if sha256_file(revision_path) != ref.sha256:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "revision file SHA256 does not match the manifest",
                details={"path": ref.path},
            )
        payload = read_revision_file(
            revision_path,
            source=paths.source,
            symbol=paths.symbol,
            timeframe=paths.timeframe,
        )
        if payload["revision_id"] != ref.revision_id:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY, "revision id does not match the manifest"
            )
        entries = payload["entries"]
        if not isinstance(entries, list) or len(entries) != ref.entries:
            raise DataError(
                DataErrorCode.FILE_INTEGRITY,
                "revision entry count does not match the manifest",
            )
        for revision_entry in entries:
            timestamp = int(revision_entry["key"][3])
            if month_of(timestamp) not in bars_by_month:
                raise DataError(
                    DataErrorCode.FILE_INTEGRITY,
                    "revision references a month absent from the manifest",
                )
    return ValidatedStore(
        manifest=manifest,
        bars_by_month=bars_by_month,
        files_by_month=files_by_month,
    )


def load_validated_store(
    paths: StorePaths, *, required: bool = True
) -> ValidatedStore | None:
    manifest = read_manifest(paths.dataset_dir, required=required, strict=True)
    if manifest is None:
        return None
    return validate_manifest_files(paths, manifest)


@dataclass(frozen=True, slots=True)
class WriteLock:
    path: Path
    token: str

    def release(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(payload, Mapping) and payload.get("token") == self.token:
            with contextlib.suppress(OSError):
                self.path.unlink()


@contextlib.contextmanager
def write_lock(paths: StorePaths) -> Iterator[WriteLock]:
    paths.dataset_dir.mkdir(parents=True, exist_ok=True)
    lock_path = paths.lock_path
    token = secrets.token_hex(16)
    payload = {
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "started_at": now_iso(),
        "tool": WRITER_TOOL,
        "token": token,
    }
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError as exc:
        holder: object = None
        try:
            holder = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            holder = None
        raise DataError(
            DataErrorCode.STORE_LOCKED,
            "dataset is already being written by another process",
            details={"lock": LOCK_NAME, "holder": holder},
        ) from exc
    created = os.fstat(fd)
    lock = WriteLock(path=lock_path, token=token)
    payload_written = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        payload_written = True
        yield lock
    except BaseException:
        # Before the payload is complete, this process is provably the only
        # creator of the path, so removing it cannot steal a foreign lock. After
        # that point only release() may remove it, and only with our token.
        if not payload_written:
            # Delete only the inode this process created. A recovery tool may
            # have removed the incomplete lock and a new writer may already
            # hold the path; that new lock must survive.
            try:
                current = os.stat(lock_path)
            except OSError:
                current = None
            if current is not None and (current.st_dev, current.st_ino) == (
                created.st_dev,
                created.st_ino,
            ):
                with contextlib.suppress(OSError):
                    lock_path.unlink()
        raise
    finally:
        lock.release()


def lock_state(paths: StorePaths) -> dict[str, object] | None:
    path = paths.lock_path
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"present": True, "readable": False}
    if not isinstance(payload, Mapping):
        return {"present": True, "readable": False}
    return {
        "present": True,
        "readable": True,
        "pid": payload.get("pid"),
        "host": payload.get("host"),
        "started_at": payload.get("started_at"),
        "tool": payload.get("tool"),
    }


def _relative_to_root(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def scan_orphans(paths: StorePaths) -> list[dict[str, object]]:
    base = paths.dataset_dir
    if not base.is_dir():
        return []
    manifest = read_manifest(base, required=False, strict=True)
    referenced = {entry.path for entry in manifest.months} if manifest else set()
    revision_refs = {ref.path for ref in manifest.revision_files} if manifest else set()
    orphans: list[dict[str, object]] = []
    for path in sorted(base.glob("v1/*/*")):
        if not path.is_file():
            continue
        relative = path.relative_to(base).as_posix()
        if ".tmp." in path.name:
            orphans.append({"kind": "temp", "path": relative})
        elif relative not in referenced:
            orphans.append(
                {"kind": "generation", "path": relative, "bytes": path.stat().st_size}
            )
    for path in sorted(base.glob("revisions/*")):
        if not path.is_file():
            continue
        relative = path.relative_to(base).as_posix()
        if ".tmp." in path.name:
            orphans.append({"kind": "temp", "path": relative})
        elif relative not in revision_refs:
            orphans.append(
                {"kind": "revision", "path": relative, "bytes": path.stat().st_size}
            )
    for path in sorted(base.glob("manifest.json.tmp.*")):
        if path.is_file():
            orphans.append({"kind": "temp", "path": path.relative_to(base).as_posix()})
    return orphans


@dataclass(frozen=True, slots=True)
class MonthPlan:
    month: str
    generation: int
    path: str
    rows: int
    inserted: int
    revisions: int
    first_open_time_ms: int
    last_open_time_ms: int
    content_hash: str
    bars: tuple[Bar, ...]


@dataclass(frozen=True, slots=True)
class ImportResult:
    status: str
    staging_path: Path
    staging_content_hash: str
    staging_bars: int
    inserted: int
    unchanged: int
    revisions: int
    plans: tuple[MonthPlan, ...]
    manifest_revision_before: int
    manifest_revision_after: int
    transaction_id: str | None
    dry_run: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "staging": str(self.staging_path),
            "staging_content_hash": self.staging_content_hash,
            "staging_bars": self.staging_bars,
            "inserted": self.inserted,
            "unchanged": self.unchanged,
            "revisions": self.revisions,
            "affected_months": [
                {
                    "month": plan.month,
                    "generation": plan.generation,
                    "path": plan.path,
                    "rows": plan.rows,
                    "inserted": plan.inserted,
                    "revisions": plan.revisions,
                    "first_open_time_ms": plan.first_open_time_ms,
                    "last_open_time_ms": plan.last_open_time_ms,
                    "content_hash": plan.content_hash,
                }
                for plan in self.plans
            ],
            "manifest_revision_before": self.manifest_revision_before,
            "manifest_revision_after": self.manifest_revision_after,
            "transaction_id": self.transaction_id,
            "dry_run": self.dry_run,
        }


def _validate_batch(
    bars: Sequence[Bar], *, source: str, symbol: str, timeframe: str
) -> tuple[Bar, ...]:
    by_key: dict[tuple[str, str, str, int], Bar] = {}
    for bar in bars:
        validate_bar(bar)
        if bar.synthetic:
            raise DataError(
                DataErrorCode.INVALID_BAR,
                "authoritative store rejects synthetic bars",
                details={"timestamp": bar.timestamp},
            )
        if bar.source != source or bar.symbol != symbol or bar.timeframe != timeframe:
            raise DataError(
                DataErrorCode.INVALID_BAR,
                "staging bar identity does not match the requested dataset",
                details={"timestamp": bar.timestamp},
            )
        existing = by_key.get(bar.key)
        if existing is not None and bar_content_hash(existing) != bar_content_hash(bar):
            raise DataError(
                DataErrorCode.REVISION_CONFLICT_IN_BATCH,
                "batch contains the same key with different business content",
                details={"timestamp": bar.timestamp},
            )
        by_key[bar.key] = bar
    return tuple(sorted(by_key.values(), key=lambda item: item.timestamp))


def _plan_import(
    paths: StorePaths,
    manifest: Manifest | None,
    validated: ValidatedStore | None,
    incoming: tuple[Bar, ...],
    *,
    dry_run: bool,
    staging_path: Path,
    staging_hash: str,
    staging_bars: int,
) -> ImportResult:
    existing = validated.bars if validated is not None else ()
    existing_keys = {bar.key for bar in existing}
    merged = merge_bars(existing, incoming)
    affected: set[str] = set()
    for bar in incoming:
        if bar.key not in existing_keys:
            affected.add(month_of(bar.timestamp))
    for revision in merged.revisions:
        affected.add(month_of(revision.key[3]))
    existing_by_month: dict[str, list[Bar]] = {}
    incoming_by_month: dict[str, list[Bar]] = {}
    for bar in existing:
        existing_by_month.setdefault(month_of(bar.timestamp), []).append(bar)
    for bar in incoming:
        incoming_by_month.setdefault(month_of(bar.timestamp), []).append(bar)
    current_by_month = (
        {entry.month: entry for entry in manifest.months} if manifest is not None else {}
    )
    plans: list[MonthPlan] = []
    for month in sorted(affected):
        month_merge = merge_bars(
            tuple(existing_by_month.get(month, ())),
            tuple(incoming_by_month.get(month, ())),
        )
        if month_merge.inserted == 0 and not month_merge.revisions:
            continue
        current = current_by_month.get(month)
        generation = _next_generation(
            paths, month, current.generation if current is not None else 0
        )
        bars = month_merge.bars
        plans.append(
            MonthPlan(
                month=month,
                generation=generation,
                path=month_path(month, generation),
                rows=len(bars),
                inserted=month_merge.inserted,
                revisions=len(month_merge.revisions),
                first_open_time_ms=bars[0].timestamp,
                last_open_time_ms=bars[-1].timestamp,
                content_hash=dataset_content_hash(bars),
                bars=bars,
            )
        )
    before = manifest.manifest_revision if manifest is not None else 0
    if not plans:
        return ImportResult(
            status="unchanged",
            staging_path=staging_path,
            staging_content_hash=staging_hash,
            staging_bars=staging_bars,
            inserted=0,
            unchanged=merged.unchanged,
            revisions=0,
            plans=(),
            manifest_revision_before=before,
            manifest_revision_after=before,
            transaction_id=None,
            dry_run=dry_run,
        )
    return ImportResult(
        status="dry_run" if dry_run else "ok",
        staging_path=staging_path,
        staging_content_hash=staging_hash,
        staging_bars=staging_bars,
        inserted=sum(plan.inserted for plan in plans),
        unchanged=merged.unchanged,
        revisions=sum(plan.revisions for plan in plans),
        plans=tuple(plans),
        manifest_revision_before=before,
        manifest_revision_after=before + 1,
        transaction_id=None,
        dry_run=dry_run,
    )


def _next_generation(paths: StorePaths, month: str, committed: int) -> int:
    """Returns the next free generation for a month.

    Orphan generations are never adopted or deleted, but they must not make the
    dataset permanently unwritable: the next import skips past them and the new
    manifest still references only its own generation.
    """
    year, _, suffix = month.partition("-")
    if not year or not suffix:
        raise DataError(
            DataErrorCode.MANIFEST_INVALID,
            "month is not in YYYY-MM form",
            details={"month": month},
        )
    highest = committed
    for candidate in paths.dataset_dir.glob(f"v1/{year}/{month}.g*.parquet"):
        name = candidate.name
        prefix = f"{month}.g"
        if not name.startswith(prefix) or not name.endswith(".parquet"):
            continue
        digits = name[len(prefix) : -len(".parquet")]
        if digits.isdigit():
            highest = max(highest, int(digits))
    return highest + 1


def _new_transaction_id(incoming_hash: str, manifest_revision: int) -> str:
    stamp = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H-%M-%SZ")
    seed = f"{stamp}:{incoming_hash}:{manifest_revision}:{secrets.token_hex(16)}"
    return f"{stamp}-{hashlib.sha256(seed.encode()).hexdigest()[:8]}"


def _month_entry(
    *,
    plan: MonthPlan,
    previous: MonthEntry | None,
    staging_relative: str,
    staging_hash: str,
    staging_bars: int,
) -> MonthEntry:
    if previous is None:
        previous_payload = {
            "generation": 0,
            "path": None,
            "sha256": None,
            "content_hash": None,
        }
        revision_number = 1
    else:
        previous_payload = {
            "generation": previous.generation,
            "path": previous.path,
            "sha256": previous.sha256,
            "content_hash": previous.content_hash,
        }
        revision_number = previous.revision + 1
    return MonthEntry(
        month=plan.month,
        path=plan.path,
        generation=plan.generation,
        sha256="",
        bytes=0,
        rows=plan.rows,
        first_open_time_ms=plan.first_open_time_ms,
        last_open_time_ms=plan.last_open_time_ms,
        content_hash=plan.content_hash,
        previous=previous_payload,
        revision=revision_number,
        written_at=now_iso(),
        source_staging={
            "path": staging_relative,
            "content_hash": staging_hash,
            "bars": staging_bars,
        },
        quality={
            "status": "UNKNOWN",
            "errors": 0,
            "warnings": 0,
            "gaps": 0,
            "unexplained_gaps": 0,
            "minute_completeness": "unknown",
            "flags": [],
        },
    )


def _commit_import(
    paths: StorePaths,
    manifest: Manifest | None,
    validated: ValidatedStore | None,
    result: ImportResult,
    *,
    staging_path: Path,
    command: str,
) -> ImportResult:
    staging_relative = _relative_to_root(paths.root, staging_path)
    merged = merge_bars(
        validated.bars if validated is not None else (),
        tuple(bar for plan in result.plans for bar in plan.bars),
    )
    revisions = list(merged.revisions) if result.revisions else []
    transaction_id = (
        _new_transaction_id(result.staging_content_hash, result.manifest_revision_before)
        if revisions
        else None
    )
    payload = None
    if revisions and transaction_id is not None:
        payload = revision_payload(
            revision_id=transaction_id,
            source=paths.source,
            symbol=paths.symbol,
            timeframe=paths.timeframe,
            committed_at=now_iso(),
            command=command,
            staging_path=staging_relative,
            staging_content_hash=result.staging_content_hash,
            staging_bars=result.staging_bars,
            revisions=revisions,
        )
    old_by_month = {entry.month: entry for entry in manifest.months} if manifest else {}
    new_entries: list[MonthEntry] = []
    for plan in result.plans:
        written = write_parquet_atomic(
            paths,
            relative_path=plan.path,
            bars=plan.bars,
            month=plan.month,
            generation=plan.generation,
        )
        entry = _month_entry(
            plan=plan,
            previous=old_by_month.get(plan.month),
            staging_relative=staging_relative,
            staging_hash=result.staging_content_hash,
            staging_bars=result.staging_bars,
        )
        new_entries.append(
            MonthEntry(
                month=entry.month,
                path=entry.path,
                generation=entry.generation,
                sha256=written.sha256,
                bytes=written.bytes,
                rows=entry.rows,
                first_open_time_ms=entry.first_open_time_ms,
                last_open_time_ms=entry.last_open_time_ms,
                content_hash=entry.content_hash,
                previous=entry.previous,
                revision=entry.revision,
                written_at=entry.written_at,
                source_staging=entry.source_staging,
                quality=entry.quality,
            )
        )
    revision_ref: RevisionRef | None = None
    if payload is not None and transaction_id is not None:
        revision_file = write_revision_atomic(paths.revisions_dir, transaction_id, payload)
        revision_ref = RevisionRef(
            revision_id=transaction_id,
            path=f"revisions/{transaction_id}.json",
            sha256=sha256_file(revision_file),
            entries=len(revisions),
            committed_at=str(payload["committed_at"]),
        )
    replaced = {entry.month for entry in new_entries}
    entries = list(new_entries)
    if manifest is not None:
        entries.extend(entry for entry in manifest.months if entry.month not in replaced)
    revision_files = list(manifest.revision_files) if manifest else []
    if revision_ref is not None:
        revision_files.append(revision_ref)
    created_at = manifest.created_at if manifest is not None else now_iso()
    new_manifest = build_manifest(
        source=paths.source,
        symbol=paths.symbol,
        timeframe=paths.timeframe,
        months=entries,
        revision_files=revision_files,
        manifest_revision=result.manifest_revision_after,
        created_at=created_at,
        last_command=command,
        writer=writer_info(),
    )
    write_manifest_atomic(paths.dataset_dir, new_manifest)
    return ImportResult(
        status=result.status,
        staging_path=result.staging_path,
        staging_content_hash=result.staging_content_hash,
        staging_bars=result.staging_bars,
        inserted=result.inserted,
        unchanged=result.unchanged,
        revisions=result.revisions,
        plans=result.plans,
        manifest_revision_before=result.manifest_revision_before,
        manifest_revision_after=result.manifest_revision_after,
        transaction_id=transaction_id,
        dry_run=result.dry_run,
    )


def _check_staging_header(inspection: StagingInspection, paths: StorePaths) -> None:
    try:
        first_line = inspection.path.read_text(encoding="utf-8").splitlines()[0]
        header = parse_store_metadata(first_line)
    except (OSError, IndexError, ValueError, RecursionError) as exc:
        raise DataError(
            DataErrorCode.STAGING_INCOMPLETE, "staging header is not readable"
        ) from exc
    if not isinstance(header, Mapping):
        raise DataError(DataErrorCode.STAGING_INCOMPLETE, "staging header is malformed")
    if (
        header.get("source") != paths.source
        or header.get("symbol") != paths.symbol
        or header.get("timeframe") != paths.timeframe
    ):
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "staging header dataset does not match the requested dataset",
        )
    if not is_bar_schema_version(header.get("schema_version")):
        raise DataError(
            DataErrorCode.SCHEMA_MISMATCH, "unsupported staging schema_version"
        )


def import_staging_file(
    staging_path: Path,
    *,
    root: Path,
    timeframe: str,
    source: str = SOURCE,
    symbol: str = SUPPORTED_SYMBOL,
    dry_run: bool = False,
    command: str = "import",
) -> ImportResult:
    """Imports one complete A1 staging file into the authoritative store."""
    if timeframe not in TIMEFRAME_ORDER:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, f"unsupported timeframe {timeframe!r}"
        )
    if source != SOURCE or symbol != SUPPORTED_SYMBOL:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "unsupported store source or symbol"
        )
    paths = StorePaths(root=Path(root), source=source, symbol=symbol, timeframe=timeframe)
    inspection = inspect_staging(Path(staging_path))
    if not inspection.complete:
        raise DataError(
            DataErrorCode.STAGING_INCOMPLETE,
            f"staging file is not complete: {inspection.reason}",
            details={"path": str(staging_path)},
        )
    _check_staging_header(inspection, paths)
    incoming = _validate_batch(
        inspection.bars, source=source, symbol=symbol, timeframe=timeframe
    )
    if dry_run:
        manifest = read_manifest(paths.dataset_dir, required=False)
        validated = (
            validate_manifest_files(paths, manifest) if manifest is not None else None
        )
        return _plan_import(
            paths,
            manifest,
            validated,
            incoming,
            dry_run=True,
            staging_path=Path(staging_path),
            staging_hash=inspection.content_hash or "",
            staging_bars=len(incoming),
        )
    with write_lock(paths):
        manifest = read_manifest(paths.dataset_dir, required=False)
        validated = (
            validate_manifest_files(paths, manifest) if manifest is not None else None
        )
        result = _plan_import(
            paths,
            manifest,
            validated,
            incoming,
            dry_run=False,
            staging_path=Path(staging_path),
            staging_hash=inspection.content_hash or "",
            staging_bars=len(incoming),
        )
        if result.status == "unchanged":
            return result
        return _commit_import(
            paths,
            manifest,
            validated,
            result,
            staging_path=Path(staging_path),
            command=command,
        )


def dataset_status(paths: StorePaths) -> dict[str, object]:
    manifest = read_manifest(paths.dataset_dir, required=False, strict=True)
    base: dict[str, object] = {
        "dataset": {
            "source": paths.source,
            "symbol": paths.symbol,
            "timeframe": paths.timeframe,
            "root": str(paths.dataset_dir),
        },
        "lock": lock_state(paths),
    }
    if manifest is None:
        base.update(
            {
                "status": "absent",
                "manifest_revision": 0,
                "months": [],
                "latest_month": None,
                "latest_file": None,
                "totals": None,
                "orphans": scan_orphans(paths),
            }
        )
        return base
    validated = validate_manifest_files(paths, manifest)
    latest = max(manifest.months, key=lambda entry: entry.month) if manifest.months else None
    base.update(
        {
            "status": "ok",
            "manifest_revision": manifest.manifest_revision,
            "generation": manifest.generation,
            "bar_schema_version": manifest.bar_schema_version,
            "months": [
                {
                    "month": entry.month,
                    "generation": entry.generation,
                    "path": entry.path,
                    "rows": entry.rows,
                    "first_open_time_ms": entry.first_open_time_ms,
                    "last_open_time_ms": entry.last_open_time_ms,
                    "content_hash": entry.content_hash,
                    "quality": entry.quality,
                }
                for entry in manifest.months
            ],
            "latest_month": latest.month if latest else None,
            "latest_file": (
                {
                    "month": latest.month,
                    "generation": latest.generation,
                    "path": latest.path,
                    "rows": latest.rows,
                    "last_open_time_ms": latest.last_open_time_ms,
                }
                if latest
                else None
            ),
            "totals": manifest.totals,
            "revision_files": len(manifest.revision_files),
            "provenance": manifest.provenance,
            "lock": lock_state(paths),
            "orphans": scan_orphans(paths),
        }
    )
    return base


def verify_dataset(paths: StorePaths) -> dict[str, object]:
    manifest = read_manifest(paths.dataset_dir, required=True, strict=True)
    assert manifest is not None
    validated = validate_manifest_files(paths, manifest)
    return {
        "status": "verified",
        "manifest_revision": manifest.manifest_revision,
        "months": len(manifest.months),
        "rows": manifest.totals["rows"],
        "first_open_time_ms": manifest.totals["first_open_time_ms"],
        "last_open_time_ms": manifest.totals["last_open_time_ms"],
        "store_content_hash": manifest.totals["store_content_hash"],
        "revision_files": len(manifest.revision_files),
        "files": [
            {
                "month": month,
                "path": info.relative_path,
                "sha256": info.sha256,
                "bytes": info.bytes,
                "rows": info.rows,
                "content_hash": info.content_hash,
            }
            for month, info in sorted(validated.files_by_month.items())
        ],
        "orphans": scan_orphans(paths),
    }


def verify_parquet_file(
    path: Path, *, expected_month: str | None = None
) -> dict[str, object]:
    read = read_parquet_file(path, expected_month=expected_month)
    return {
        "status": "verified",
        "file": str(path),
        "rows": read.info.rows,
        "first_open_time_ms": read.info.first_open_time_ms,
        "last_open_time_ms": read.info.last_open_time_ms,
        "content_hash": read.info.content_hash,
        "sha256": read.info.sha256,
        "bytes": read.info.bytes,
        "month": read.info.month,
        "generation": read.info.generation,
        "parquet_schema_version": int(
            read.metadata.get("quant.parquet_schema_version", "0")
        ),
        "bar_schema_version": int(read.metadata.get("quant.bar_schema_version", "0")),
    }
