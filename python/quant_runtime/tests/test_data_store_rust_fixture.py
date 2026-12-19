"""Reproduce the Rust reader's tiny, entirely invented A2 generation.

From python/quant_runtime, set PYTHONPATH to src and run
python tests/test_data_store_rust_fixture.py to refresh it intentionally.
"""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from quant_runtime.data import store
from quant_runtime.data.store_manifest import month_path

from store_helpers import BASE, bar, paths

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "crates/engine/tests/fixtures/a2_synthetic.parquet"


def _generation(root: Path) -> bytes:
    # The production store requires synthetic=False even for these made-up rows.
    rows = [
        replace(bar(BASE, close=2001.25, ingest_time=BASE + 120_123), spread_points=None),
        replace(
            bar(BASE + 60_000, close=2003.5, ingest_time=BASE + 120_987),
            tick_volume=4_294_967_301,
        ),
    ]
    # Freeze only the footer clock. Keep the production encoder and read-back checks.
    with patch.object(store, "now_iso", return_value="2026-01-01T00:03:00.000Z"):
        result = store.write_parquet_atomic(
            paths(root),
            relative_path=month_path("2026-01", 1),
            bars=rows,
            month="2026-01",
            generation=1,
        )
    return result.path.read_bytes()


def test_rust_fixture_matches_python_writer(tmp_path: Path) -> None:
    generated = _generation(tmp_path)
    assert FIXTURE.read_bytes() == generated


if __name__ == "__main__":
    if not Path(store.__file__).resolve().is_relative_to(ROOT / "python/quant_runtime/src"):
        raise SystemExit("Set PYTHONPATH to this checkout's python/quant_runtime/src")
    with TemporaryDirectory() as temp:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_bytes(_generation(Path(temp)))
