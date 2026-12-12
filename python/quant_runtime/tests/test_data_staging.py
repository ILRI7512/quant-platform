"""NDJSON staging: completeness, atomicity, idempotency and git safety."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from quant_runtime.data.contract import SOURCE, Bar, dataset_content_hash
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.staging import (
    inspect_staging,
    read_staging,
    stage_bars,
    staging_path,
)

BASE = 1_704_499_200_000  # Saturday 00:00Z
HOUR = 3_600_000


def bar(timestamp: int, *, ingest_time: int | None = None, close: float = 2001.0) -> Bar:
    return Bar(
        schema_version=1,
        source=SOURCE,
        symbol="XAUUSDm",
        timeframe="H1",
        timestamp=timestamp,
        close_time=timestamp + HOUR,
        open=2000.0,
        high=2002.0,
        low=1998.0,
        close=close,
        tick_volume=10,
        real_volume=2,
        spread_points=20,
        synthetic=False,
        ingest_time=BASE + 10 * HOUR if ingest_time is None else ingest_time,
    )


def write(root: Path, bars: list[Bar], start: int = BASE, end: int = BASE + 5 * HOUR) -> Path:
    return stage_bars(
        bars,
        root=root,
        timeframe="H1",
        requested_from=start,
        requested_to=end,
    )


class TestCompleteFiles:
    def test_header_rows_and_footer_are_complete(self, tmp_path: Path) -> None:
        bars = [bar(BASE + index * HOUR) for index in range(3)]
        path = write(tmp_path, bars)
        payload = inspect_staging(path)
        assert payload.complete
        assert payload.bars == tuple(bars)
        assert payload.advertised_bars == 3
        assert payload.content_hash == dataset_content_hash(bars)
        lines = path.read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        footer = json.loads(lines[-1])
        assert header["type"] == "header"
        assert header["schema_version"] == 1
        assert header["symbol"] == "XAUUSDm"
        assert header["timeframe"] == "H1"
        assert header["bars"] == 3
        assert header["content_hash"] == footer["content_hash"]
        assert footer == {"type": "complete", "bars": 3, "content_hash": header["content_hash"]}
        assert header["requested_from"].endswith("Z")

    def test_rows_are_strictly_ascending(self, tmp_path: Path) -> None:
        bars = [bar(BASE + index * HOUR) for index in range(3)]
        path = write(tmp_path, bars)
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:-1]]
        assert [row["timestamp"] for row in rows] == sorted(row["timestamp"] for row in rows)

    def test_unsorted_input_is_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(DataError):
            write(tmp_path, [bar(BASE + 2 * HOUR), bar(BASE + HOUR)])

    def test_empty_data_still_has_a_complete_footer(self, tmp_path: Path) -> None:
        path = write(tmp_path, [])
        inspection = inspect_staging(path)
        assert inspection.complete
        assert inspection.bars == ()
        assert len(path.read_text(encoding="utf-8").splitlines()) == 2

    def test_read_staging_returns_verified_bars(self, tmp_path: Path) -> None:
        bars = [bar(BASE), bar(BASE + HOUR)]
        path = write(tmp_path, bars)
        assert read_staging(path) == tuple(bars)


class TestIncompleteFiles:
    def test_missing_footer_is_incomplete(self, tmp_path: Path) -> None:
        path = write(tmp_path, [bar(BASE), bar(BASE + HOUR)])
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        inspection = inspect_staging(path)
        assert not inspection.complete
        assert "footer" in (inspection.reason or "")

    def test_truncated_json_row_is_incomplete(self, tmp_path: Path) -> None:
        path = write(tmp_path, [bar(BASE), bar(BASE + HOUR)])
        text = path.read_text(encoding="utf-8")
        path.write_text(text[: len(text) // 2], encoding="utf-8")
        inspection = inspect_staging(path)
        assert not inspection.complete

    def test_hash_mismatch_is_incomplete(self, tmp_path: Path) -> None:
        path = write(tmp_path, [bar(BASE)])
        payload = path.read_text(encoding="utf-8").rstrip().splitlines()
        footer = json.loads(payload[-1])
        footer["content_hash"] = "0" * 64
        payload[-1] = json.dumps(footer)
        path.write_text("\n".join(payload) + "\n", encoding="utf-8")
        assert not inspect_staging(path).complete

    def test_read_staging_refuses_incomplete_data(self, tmp_path: Path) -> None:
        path = write(tmp_path, [bar(BASE)])
        path.write_text("", encoding="utf-8")
        with pytest.raises(DataError) as exc:
            read_staging(path)
        assert exc.value.code is DataErrorCode.STAGING_INCOMPLETE

    def test_missing_file_is_incomplete(self, tmp_path: Path) -> None:
        with pytest.raises(DataError) as exc:
            inspect_staging(tmp_path / "absent.ndjson")
        assert exc.value.code is DataErrorCode.STAGING_INCOMPLETE


class TestIdempotency:
    def test_repeating_the_same_write_produces_the_same_logical_hash(self, tmp_path: Path) -> None:
        bars = [bar(BASE + index * HOUR) for index in range(4)]
        first = write(tmp_path, bars)
        before = inspect_staging(first).content_hash
        second = write(tmp_path, bars)
        assert second == first
        assert inspect_staging(second).content_hash == before

    def test_different_ingest_time_does_not_change_the_logical_hash(self, tmp_path: Path) -> None:
        bars = [bar(BASE, ingest_time=BASE), bar(BASE + HOUR, ingest_time=BASE)]
        first = inspect_staging(write(tmp_path, bars)).content_hash
        later = [
            bar(BASE, ingest_time=BASE + 100 * HOUR),
            bar(BASE + HOUR, ingest_time=BASE + 100 * HOUR),
        ]
        second = inspect_staging(write(tmp_path, later)).content_hash
        assert first == second

    def test_content_change_changes_the_logical_hash(self, tmp_path: Path) -> None:
        first = inspect_staging(write(tmp_path, [bar(BASE)])).content_hash
        second = inspect_staging(write(tmp_path, [bar(BASE, close=1999.0)])).content_hash
        assert first != second

    def test_path_is_deterministic_from_the_requested_range(self, tmp_path: Path) -> None:
        expected = staging_path(
            tmp_path,
            source=SOURCE,
            symbol="XAUUSDm",
            timeframe="H1",
            requested_from=BASE,
            requested_to=BASE + 5 * HOUR,
        )
        assert write(tmp_path, [bar(BASE)]) == expected


class TestGitSafety:
    def test_an_ignored_root_outside_a_repository_is_allowed(self, tmp_path: Path) -> None:
        assert inspect_staging(write(tmp_path, [bar(BASE)])).complete

    def test_an_unignored_path_inside_the_repository_is_refused(self) -> None:
        repo = Path(__file__).resolve().parents[3]
        root = repo / "a1-staging-unsafe-test"
        try:
            with pytest.raises(DataError) as exc:
                write(root, [bar(BASE)])
            assert exc.value.code is DataErrorCode.STAGING_UNSAFE_ROOT
        finally:
            shutil.rmtree(root, ignore_errors=True)
