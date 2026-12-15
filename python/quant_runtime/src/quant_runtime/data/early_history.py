"""Explicit, read-only A1-D09 evidence across the five Store timeframes."""

from __future__ import annotations

import hashlib
import json
import stat
import struct
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from itertools import chain, islice, pairwise
from os import stat_result
from pathlib import Path
from typing import Any

from .contract import SOURCE, SUPPORTED_SYMBOL
from .errors import DataError, DataErrorCode
from .store import StorePaths, validate_manifest_files
from .store_manifest import Manifest, month_path
from .timeframes import DAY_MS, TIMEFRAME_ORDER

_SAMPLE_SIZE = 20
_WINDOW_SIZE = 5
_Point = tuple[int, float, float, float, float, int]  # UTC open, OHLC, tick volume


@contextmanager
def _store_errors(timeframe: str) -> Iterator[None]:
    """Do not expose paths, metadata or exception details supplied by the Store."""
    try:
        yield
        return
    except DataError as exc:
        code = exc.code
        if code in (DataErrorCode.INVALID_BAR, DataErrorCode.SCHEMA_MISMATCH):
            code = DataErrorCode.FILE_INTEGRITY
    except FileNotFoundError:
        code = DataErrorCode.FILE_INTEGRITY
    except OSError:
        code = DataErrorCode.STORE_IO
    except (TypeError, ValueError, OverflowError, RecursionError, struct.error):
        code = DataErrorCode.FILE_INTEGRITY
    raise DataError(code, "cannot validate early-history input", details={"timeframe": timeframe})


def _checked_stat(node: Path) -> stat_result:
    info = node.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise DataError(DataErrorCode.FILE_INTEGRITY, "redirected Store path")
    return info


def _root_exists(root: Path) -> bool:
    # Windows can report a missing path when a parent is actually a file.
    # Only inspect ancestors of a missing root, stopping at the first match.
    node = root
    while True:
        try:
            info = _checked_stat(node)
        except FileNotFoundError:
            if node == node.parent:
                raise
            node = node.parent
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid Store root")
        return node == root


def _check_child_file(root: Path, path: Path) -> None:
    # Check each component before touching its children, including NTFS junctions.
    node = root
    for part in path.relative_to(root).parts:
        node = node / part
        info = _checked_stat(node)
        if node == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid Store file")
        elif not stat.S_ISDIR(info.st_mode):
            raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid Store directory")


def _manifest_bytes(paths: StorePaths) -> bytes | None:
    if not _root_exists(paths.root):
        return None
    try:
        _check_child_file(paths.root, paths.manifest_path)
        return paths.manifest_path.read_bytes()
    except FileNotFoundError:
        return None


def _parse_manifest(raw: bytes) -> Manifest:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    def invalid_constant(_: str) -> None:
        raise ValueError("invalid JSON constant")

    try:
        payload = json.loads(
            raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant,
        )
        return Manifest.from_dict(payload)
    except (ValueError, RecursionError):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "invalid manifest JSON") from None


def _read_sample(paths: StorePaths) -> tuple[tuple[_Point, ...], dict[str, Any]]:
    """Validate each committed file once and retain only the earliest observations."""
    raw = _manifest_bytes(paths)
    if raw is None:
        return (), {
            "availability": "missing_manifest",
            "manifest_sha256": None,
            "file_sha256": {},
            "revision_sha256": {},
            "rows": None,
            "first_open_time_ms": None,
            "last_open_time_ms": None,
        }

    manifest = _parse_manifest(raw)
    if (manifest.source, manifest.symbol, manifest.timeframe) != (
        paths.source, paths.symbol, paths.timeframe,
    ):
        raise DataError(DataErrorCode.MANIFEST_INVALID, "invalid Store identity")
    sample: tuple[_Point, ...] = ()
    if manifest.months:
        # Only check committed canonical paths. Never resolve an untrusted reference.
        for entry in manifest.months:
            if entry.path != month_path(entry.month, entry.generation):
                raise DataError(DataErrorCode.MANIFEST_INVALID, "invalid monthly path")
            _check_child_file(paths.root, paths.dataset_dir / entry.path)
        for ref in manifest.revision_files:
            if ":" in ref.revision_id or ref.path != f"revisions/{ref.revision_id}.json":
                raise DataError(DataErrorCode.MANIFEST_INVALID, "invalid revision path")
            _check_child_file(paths.root, paths.dataset_dir / ref.path)
        dataset = validate_manifest_files(paths, manifest)
        ordered = chain.from_iterable(dataset.bars_by_month.values())
        sample = tuple(
            (bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.tick_volume)
            for bar in islice(ordered, _SAMPLE_SIZE)
        )
    elif manifest.revision_files:
        raise DataError(DataErrorCode.MANIFEST_INVALID, "invalid empty Store manifest")

    return sample, {
        "availability": "available" if len(sample) >= _WINDOW_SIZE else "insufficient_bars",
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "file_sha256": manifest.file_sha256,
        "revision_sha256": {ref.path: ref.sha256 for ref in manifest.revision_files},
        "rows": manifest.rows_total,
        "first_open_time_ms": manifest.first_timestamp,
        "last_open_time_ms": manifest.last_timestamp,
    }


def _intervals(points: tuple[_Point, ...]) -> list[int]:
    return [right[0] - left[0] for left, right in pairwise(points)]


def _window(
    points: tuple[_Point, ...], start: int | None, end: int | None,
) -> dict[str, Any]:
    return {
        "first_open_time_ms": points[0][0],
        "last_open_time_ms": points[-1][0],
        "sample_count": len(points),
        "intervals_ms": _intervals(points),
        "intersects_requested": any(
            (start is None or start <= ts) and (end is None or ts < end)
            for ts, *_ in points
        ),
    }


def _groups(
    windows: dict[tuple[_Point, ...], list[str]],
    evidence: dict[str, dict[str, Any]],
    start: int | None,
    end: int | None,
) -> list[dict[str, Any]]:
    """Keep maximal groups per exact window, without chaining adjacent start dates."""
    groups = []
    for points, members in windows.items():
        first = {tf: evidence[tf]["first_open_time_ms"] for tf in members}
        previous: set[str] = set()
        for left in sorted(set(first.values())):
            group = [tf for tf in members if left <= first[tf] <= left + DAY_MS]
            if len(group) < 2 or previous.issuperset(group):
                continue
            previous = set(group)
            groups.append({
                "timeframes": group,
                "fields_match": True,
                **_window(points, start, end),
            })
    return groups


def build_early_history_diagnostic(
    paths: StorePaths, *, requested_from: int | None = None, requested_to: int | None = None,
) -> dict[str, Any]:
    """Diagnose all timeframes. The request annotates evidence, never shifts the sample."""
    if (paths.source, paths.symbol, paths.timeframe) != (SOURCE, SUPPORTED_SYMBOL, "M1"):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "unsupported early-history Store identity")
    for bound in (requested_from, requested_to):
        if bound is not None and type(bound) is not int:
            raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected a UTC millisecond timestamp")
    if requested_from is not None and requested_to is not None and requested_from >= requested_to:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected requested_from < requested_to")

    evidence: dict[str, dict[str, Any]] = {}
    windows: dict[tuple[_Point, ...], list[str]] = defaultdict(list)
    samples = []
    for tf in TIMEFRAME_ORDER:
        with _store_errors(tf):
            sample, item = _read_sample(replace(paths, timeframe=tf))

        samples.append({point[0]: point for point in sample})
        candidates = []
        for i in range(len(sample) - _WINDOW_SIZE + 1):
            points = sample[i:i + _WINDOW_SIZE]
            if all(step == DAY_MS for step in _intervals(points)):
                # A shared key requires identical opens AND per-open OHLC/tick values.
                windows[points].append(tf)
                candidates.append(_window(points, requested_from, requested_to))
        evidence[tf] = {
            **item,
            "sample_count": len(sample),
            "intervals_ms": _intervals(sample),
            "candidates": candidates,
        }

    # An independent commit between timeframe reads could create a match that
    # never existed. Recheck bytes/absence without parsing or loading bars again.
    for tf, item in evidence.items():
        with _store_errors(tf):
            raw = _manifest_bytes(replace(paths, timeframe=tf))
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        if digest != item["manifest_sha256"]:
            raise DataError(
                DataErrorCode.STORE_IO, "Store manifest changed during early-history scan",
                retryable=True, details={"timeframe": tf},
            )

    common = set.intersection(*(set(sample) for sample in samples))
    groups = _groups(windows, evidence, requested_from, requested_to)
    matches = [group["timeframes"] for group in groups]
    all_matched = any(len(group) == len(TIMEFRAME_ORDER) for group in matches)
    cooccurring = [group for group in matches if len(group) >= 3]
    for tf, item in evidence.items():
        item["early_history_daily_like"] = any(tf in group for group in cooccurring)
    candidates_by_tf = [tf for tf, item in evidence.items() if item["candidates"]]
    insufficient = [tf for tf, item in evidence.items() if item["availability"] != "available"]
    joint = "MATCH" if all_matched else "UNKNOWN" if candidates_by_tf or insufficient else "NO_MATCH"
    return {
        "read_only": True,
        "source": paths.source,
        "symbol": paths.symbol,
        "timeframes": list(TIMEFRAME_ORDER),
        "requested": {"from_ms": requested_from, "to_ms": requested_to, "boundary": "[from,to)"},
        "minute_completeness": "UNKNOWN",
        "joint_result": joint,
        "early_history_daily_like": all_matched,
        "partial_early_history_daily_like": bool(candidates_by_tf) and not all_matched,
        "cooccurrence": bool(cooccurring),
        "candidate_timeframes": candidates_by_tf,
        "matched_timeframes": [tf for tf in evidence if any(tf in group for group in matches)],
        "insufficient_timeframes": insufficient,
        "common_open_count": len(common),
        "fields_match": all(len({sample[ts] for sample in samples}) == 1 for ts in common)
        if common else None,
        "groups": groups,
        "evidence": evidence,
    }
