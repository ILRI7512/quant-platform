"""Request-level cross-timeframe ratios and exact OHLC comparisons."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from quant_runtime.data import quality

from store_helpers import BASE, MONTH_MS, bars, paths
from test_data_quality import import_bars, m1_to_m5, m1_to_timeframe


@pytest.mark.parametrize("mismatch", [False, True], ids=["match", "mismatch"])
def test_partial_reference_counts_only_compared_bars(tmp_path: Path, mismatch: bool) -> None:
    root = tmp_path / "data"
    m1 = bars(10)
    m5 = m1_to_m5(m1)
    if mismatch:
        m5[0] = replace(m5[0], close=m5[0].close + 0.25)
    import_bars(root, m5, "M5")
    import_bars(root, m1[:-1])

    report = quality.build_quality_report(paths(root, "M5"), cross_timeframes=["M1"])
    cross = report["cross_timeframe"]
    (pair,) = cross["reports"]
    assert cross["status"] == pair["status"] == "UNKNOWN"
    assert pair["target_bars"] == 2
    assert pair["compared"] == pair["insufficient"] == 1
    assert pair["mismatched"] == int(mismatch)
    assert pair["mismatch_ratio"] == (1.0 if mismatch else 0.0)


@pytest.mark.parametrize("broken", [False, True])
def test_missing_explicit_reference_has_no_denominator(tmp_path: Path, broken: bool) -> None:
    root = tmp_path / "data"
    targets = m1_to_m5(bars(15))
    import_bars(root, targets, "M5")
    if broken:
        import_bars(root, bars(15))
        paths(root).manifest_path.write_bytes(b"broken")
    report = quality.build_quality_report(
        paths(root, "M5"), requested_to=targets[2].timestamp, cross_timeframes=["M1"]
    )
    (pair,) = report["cross_timeframe"]["reports"]
    reason = "unreadable" if broken else "missing"
    assert f"cross_timeframe_reference_{reason}" in {issue["code"] for issue in report["issues"]}
    assert pair["target_bars"] == pair["insufficient"] == 2
    assert pair["status"] == "UNKNOWN"
    assert pair["compared"] == pair["mismatched"] == 0
    assert pair["mismatch_ratio"] is None


@pytest.mark.parametrize(
    "first_minute, targets", [(1, 0), (0, 1)], ids=["no-target-opens", "incomplete-reference"]
)
def test_no_comparable_target_has_no_ratio(
    tmp_path: Path, first_minute: int, targets: int
) -> None:
    root = tmp_path / "data"
    m1 = bars(5)
    import_bars(root, m1[:-1])
    import_bars(root, m1_to_m5(m1), "M5")
    report = quality.build_quality_report(
        paths(root), requested_from=m1[first_minute].timestamp, cross_timeframes=["M5"]
    )
    (pair,) = report["cross_timeframe"]["reports"]
    assert pair["status"] == "UNKNOWN"
    assert pair["target_bars"] == pair["insufficient"] == targets
    assert pair["compared"] == pair["mismatched"] == 0
    assert pair["mismatch_ratio"] is None


@pytest.mark.parametrize("cross_month", [False, True], ids=["one-month", "two-months"])
@pytest.mark.parametrize("count, status", [(1, "PASS_WITH_WARNINGS"), (2, "INCOMPLETE")])
def test_one_percent_boundary_per_request(
    tmp_path: Path, cross_month: bool, count: int, status: str
) -> None:
    root = tmp_path / "data"
    # Put every in-window difference in January. Across months, January alone has 50 targets.
    start = BASE + MONTH_MS - 250 * 60_000 if cross_month else BASE
    m1 = bars(505, start=start)
    m5 = m1_to_m5(m1)
    # An extra difference right at the exclusive end must not count.
    m5[-1] = replace(m5[-1], close=m5[-1].close + 0.25)
    for index in range(count):
        m5[index] = replace(m5[index], close=m5[index].close + 0.25)
    import_bars(root, m1)
    import_bars(root, m5, "M5")
    report = quality.build_quality_report(
        paths(root), requested_to=m5[-1].timestamp, cross_timeframes=["M5"]
    )
    (pair,) = report["cross_timeframe"]["reports"]
    assert pair["target_bars"] == pair["compared"] == 100
    assert pair["insufficient"] == 0
    assert pair["mismatched"] == count
    assert pair["mismatch_ratio"] == count / 100
    assert pair["status"] == status


def test_exact_ohlc_comparison_below_one_micro_unit(tmp_path: Path) -> None:
    root = tmp_path / "data"
    m1 = bars(5)
    (target,) = m1_to_m5(m1)
    import_bars(root, m1)
    import_bars(root, [replace(target, close=target.close + 5e-7)], "M5")
    report = quality.build_quality_report(paths(root, "M5"))
    (pair,) = report["cross_timeframe"]["reports"]
    assert pair["mismatched"] == pair["compared"] == 1
    assert pair["mismatch_ratio"] == 1.0
    assert pair["status"] == "INCOMPLETE"


def test_repeated_references_preserve_pair_ratios_and_share_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    m1 = bars(30)
    m5 = m1_to_m5(m1)
    m5[2] = replace(m5[2], close=m5[2].close + 0.25)
    import_bars(root, m1)
    import_bars(root, m5[:-1], "M5")
    import_bars(root, m1_to_timeframe(m1, "M15"), "M15")
    reads: list[Path] = []
    original = quality.read_manifest_bytes

    def read(dataset_dir: Path) -> bytes | None:
        reads.append(dataset_dir)
        return original(dataset_dir)

    monkeypatch.setattr(quality, "read_manifest_bytes", read)
    validated = []
    validate = quality.validate_manifest_files

    def capture(store, manifest):
        validated.append(store.timeframe)
        return validate(store, manifest)

    monkeypatch.setattr(quality, "validate_manifest_files", capture)
    report = quality.build_quality_report(paths(root, "M15"), cross_timeframes=["m5 ", "M1", "M5"])
    pairs = report["cross_timeframe"]["reports"]
    assert validated == ["M15", "M5", "M1"]
    assert [i["code"] for i in report["issues"]].count("cross_timeframe_insufficient_reference") == 2
    assert len(reads) == 3
    assert set(reads) == {paths(root, tf).dataset_dir for tf in ("M15", "M1", "M5")}
    assert [(p["reference_timeframe"], p["compared"], p["mismatch_ratio"]) for p in pairs] == [
        ("M5", 1, 1.0),
        ("M1", 2, 0.0),
        ("M5", 1, 1.0),
    ]
