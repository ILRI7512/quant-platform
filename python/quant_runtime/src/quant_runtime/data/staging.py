"""A1 NDJSON staging: inspectable, atomic and explicitly not authoritative.

Staging exists so A1 can prove pagination, normalization, deduplication and
idempotency before A2 invents a Parquet store. It is not a second canonical
store: the path is under the git-ignored data/ tree, and A2 supersedes it.

A file is complete only when its final line says so. A crash while writing
leaves a temp file, never a truncated file with a valid name.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from quant_runtime.data.contract import (
    SCHEMA_VERSION,
    SOURCE,
    SUPPORTED_SYMBOL,
    Bar,
    bar_from_json_dict,
    dataset_content_hash,
    is_bar_schema_version,
    iso_utc,
    parse_utc_ms,
    strict_sorted_unique,
)
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store_manifest import parse_store_metadata

WRITER = "quant-runtime/0.1.0 (M4-A1 staging)"


def default_data_root() -> Path:
    """The repository-ignored data root, overridable for tests and operators."""
    configured = os.environ.get("QUANT_DATA_ROOT")
    return Path(configured) if configured else Path("data")


def _repo_root(path: Path) -> Path | None:
    probe = path
    while True:
        if (probe / ".git").exists():
            return probe
        if probe.parent == probe:
            return None
        probe = probe.parent


def ensure_untracked_destination(path: Path) -> None:
    """Refuses to stage inside a git repository unless data/ is ignored.

    Outside a repository there is nothing to protect. Inside one, a destination
    that git does not ignore is a real risk of committing market data, so the
    write is rejected rather than trusted to the operator.
    """
    target = path.resolve()
    repo = _repo_root(target.parent)
    if repo is None:
        return
    try:
        relative = target.relative_to(repo)
    except ValueError:
        return
    completed = subprocess.run(
        ["git", "-C", str(repo), "check-ignore", "-q", "--", str(relative)],
        check=False,
        capture_output=True,
        timeout=10,
    )
    if completed.returncode != 0:
        # 1 means "not ignored"; any other non-zero means git could not answer
        # the question. Both are unsafe, so neither is treated as permission.
        raise DataError(
            DataErrorCode.STAGING_UNSAFE_ROOT,
            "staging destination is inside a git repository but is not provably ignored",
            details={"path": str(relative), "check_ignore_returncode": completed.returncode},
        )


def _stamp(timestamp_ms: int) -> str:
    return iso_utc(timestamp_ms).replace("-", "").replace(":", "").replace(".", "")


def staging_path(
    root: Path,
    *,
    source: str,
    symbol: str,
    timeframe: str,
    requested_from: int,
    requested_to: int,
) -> Path:
    return (
        root
        / "staging"
        / source
        / symbol
        / timeframe
        / f"{_stamp(requested_from)}_{_stamp(requested_to)}.ndjson"
    )


def _line(payload: dict[str, object]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def header_payload(
    *,
    source: str,
    symbol: str,
    timeframe: str,
    requested_from: int,
    requested_to: int,
    bars: int,
    content_hash: str,
) -> dict[str, object]:
    return {
        "type": "header",
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "symbol": symbol,
        "timeframe": timeframe,
        "requested_from": iso_utc(requested_from),
        "requested_to": iso_utc(requested_to),
        "bars": bars,
        "content_hash": content_hash,
        "writer": WRITER,
    }


def stage_bars(
    bars: Sequence[Bar],
    *,
    root: Path,
    source: str = SOURCE,
    symbol: str = SUPPORTED_SYMBOL,
    timeframe: str,
    requested_from: int,
    requested_to: int,
) -> Path:
    """Atomically writes a complete staging file and returns its path.

    The content hash is computed before the first byte is written, so a header
    cannot advertise a hash that the footer then disagrees with.
    """
    if source != SOURCE or symbol != SUPPORTED_SYMBOL:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "unsupported staging source or symbol")
    strict_sorted_unique(bars)
    for bar in bars:
        if bar.timeframe != timeframe:
            raise DataError(
                DataErrorCode.INVALID_BAR,
                f"bar timeframe {bar.timeframe!r} does not match staging timeframe {timeframe!r}",
            )
    content_hash = dataset_content_hash(bars)
    target = staging_path(
        root,
        source=source,
        symbol=symbol,
        timeframe=timeframe,
        requested_from=requested_from,
        requested_to=requested_to,
    )
    ensure_untracked_destination(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                _line(
                    header_payload(
                        source=source,
                        symbol=symbol,
                        timeframe=timeframe,
                        requested_from=requested_from,
                        requested_to=requested_to,
                        bars=len(bars),
                        content_hash=content_hash,
                    )
                )
                + "\n"
            )
            for bar in bars:
                handle.write(_line(bar.to_json_dict()) + "\n")
            handle.write(
                _line({"type": "complete", "bars": len(bars), "content_hash": content_hash})
                + "\n"
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        finally:
            raise
    return target


@dataclass(frozen=True, slots=True)
class StagingInspection:
    path: Path
    complete: bool
    bars: tuple[Bar, ...]
    content_hash: str | None
    advertised_bars: int | None
    reason: str | None


def _json_object(line: str) -> dict[str, object]:
    """Every staging line must decode to an object, including the envelope."""
    payload = parse_store_metadata(line)
    if not isinstance(payload, dict):
        raise ValueError("staging line must be a JSON object")
    return payload


def inspect_staging(path: Path) -> StagingInspection:
    """Reads and verifies a staging file without trusting its footer."""
    if not path.is_file():
        raise DataError(DataErrorCode.STAGING_INCOMPLETE, f"staging file is missing: {path}")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise DataError(DataErrorCode.STAGING_INCOMPLETE, "staging file is not UTF-8") from exc
    if not lines:
        return StagingInspection(path, False, (), None, None, "empty file")
    try:
        header = _json_object(lines[0])
    except (ValueError, RecursionError) as exc:
        raise DataError(DataErrorCode.STAGING_INCOMPLETE, "staging header is not JSON") from exc
    if header.get("type") != "header":
        raise DataError(DataErrorCode.STAGING_INCOMPLETE, "staging first line is not a header")
    if not is_bar_schema_version(header.get("schema_version")):
        raise DataError(
            DataErrorCode.SCHEMA_MISMATCH,
            f"staging schema_version {header.get('schema_version')!r} is not {SCHEMA_VERSION}",
        )
    if len(lines) < 2:
        return StagingInspection(path, False, (), None, header.get("bars"), "no footer")
    try:
        footer = _json_object(lines[-1])
    except (ValueError, RecursionError):
        return StagingInspection(path, False, (), None, header.get("bars"), "footer is not JSON")
    bars: list[Bar] = []
    for line in lines[1:-1]:
        try:
            row = _json_object(line)
        except (ValueError, RecursionError) as exc:
            return StagingInspection(path, False, (), None, header.get("bars"), str(exc))
        try:
            bars.append(bar_from_json_dict(row))
        except DataError as exc:
            return StagingInspection(path, False, (), None, header.get("bars"), str(exc))
    content_hash = dataset_content_hash(bars)
    if footer.get("type") != "complete":
        return StagingInspection(
            path, False, tuple(bars), content_hash, header.get("bars"), "missing complete footer"
        )
    if footer.get("bars") != len(bars):
        return StagingInspection(
            path, False, tuple(bars), content_hash, header.get("bars"), "footer bar count mismatch"
        )
    if footer.get("content_hash") != content_hash:
        return StagingInspection(
            path, False, tuple(bars), content_hash, header.get("bars"), "footer hash mismatch"
        )
    if header.get("bars") != len(bars):
        return StagingInspection(
            path, False, tuple(bars), content_hash, header.get("bars"), "header bar count mismatch"
        )
    if header.get("content_hash") != content_hash:
        return StagingInspection(
            path, False, tuple(bars), content_hash, header.get("bars"), "header hash mismatch"
        )
    return StagingInspection(path, True, tuple(bars), content_hash, len(bars), None)


def read_staging(path: Path) -> tuple[Bar, ...]:
    inspection = inspect_staging(path)
    if not inspection.complete:
        raise DataError(
            DataErrorCode.STAGING_INCOMPLETE,
            f"staging file is not complete: {inspection.reason}",
            details={"path": str(path)},
        )
    return inspection.bars


@dataclass(frozen=True, slots=True)
class StagingCandidate:
    path: Path
    complete: bool
    bars: int
    last_timestamp: int | None
    requested_to: int | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class StagingSelection:
    path: Path
    last_timestamp: int
    requested_to: int | None
    basis: str
    candidates: tuple[StagingCandidate, ...]


def _header_requested_to(path: Path) -> int | None:
    try:
        header = _json_object(path.read_text(encoding="utf-8").splitlines()[0])
        return parse_utc_ms(str(header["requested_to"]))
    except (OSError, IndexError, ValueError, TypeError, KeyError, RecursionError):
        return None


def select_latest_staging(
    root: Path, *, source: str, symbol: str, timeframe: str
) -> StagingSelection | None:
    """Selects the complete staging file with the newest market timestamp.

    File mtime is deliberately ignored: rewriting an older requested range
    updates mtime without making its market data newer. Candidates are scoped by
    the source/symbol/timeframe path, verified with inspect_staging(), and a
    non-empty complete file is required. Ties are resolved deterministically by
    requested_to and then filename; the basis is returned for CLI output.
    """
    directory = root / "staging" / source / symbol / timeframe
    if not directory.is_dir():
        return None
    candidates: list[StagingCandidate] = []
    for path in directory.glob("*.ndjson"):
        try:
            inspection = inspect_staging(path)
        except DataError as error:
            candidates.append(
                StagingCandidate(path, False, 0, None, _header_requested_to(path), str(error))
            )
            continue
        last_timestamp = inspection.bars[-1].timestamp if inspection.bars else None
        candidates.append(
            StagingCandidate(
                path=path,
                complete=inspection.complete,
                bars=len(inspection.bars),
                last_timestamp=last_timestamp,
                requested_to=_header_requested_to(path),
                reason=inspection.reason
                if not inspection.complete
                else (None if inspection.bars else "complete but empty"),
            )
        )
    eligible = [
        candidate
        for candidate in candidates
        if candidate.complete and candidate.last_timestamp is not None
    ]
    if not eligible:
        return None
    eligible.sort(
        key=lambda item: (
            -int(item.last_timestamp or 0),
            -int(item.requested_to or 0),
            item.path.name,
        )
    )
    selected = eligible[0]
    return StagingSelection(
        path=selected.path,
        last_timestamp=int(selected.last_timestamp or 0),
        requested_to=selected.requested_to,
        basis="latest last-bar timestamp; then latest requested_to; then filename ascending",
        candidates=tuple(sorted(candidates, key=lambda item: item.path.name)),
    )


def latest_staging(root: Path, *, source: str, symbol: str, timeframe: str) -> Path | None:
    selection = select_latest_staging(root, source=source, symbol=symbol, timeframe=timeframe)
    return selection.path if selection is not None else None
