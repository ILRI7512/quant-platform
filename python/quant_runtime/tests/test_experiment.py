"""Cross-module acceptance of the deterministic, synthetic research bundle."""
import hashlib
import json

from quant_runtime.experiment import build_experiment


def test_studies_bound_to_demo_with_locked_test_windows_and_costs():
    data = build_experiment()
    snapshot = data["snapshot"]
    payload = json.loads(snapshot["payload"])
    assert payload["kind"] == "demo"
    study = data["study"]
    assert hashlib.sha256(snapshot["payload"].encode()).hexdigest() == study["sha256"]
    assert study["sha256"] == snapshot["sha256"]
    assert [s["horizon"] for s in study["series"]] == [5, 15, 30]
    for series in study["series"]:
        predictions = series["predictions"]
        folds = series["folds"]
        assert len(folds) == 4 and folds[-1]["holdout"]
        assert predictions[0]["time_ms"] == payload["from"] + 48 * 3_600_000
        assert predictions[-1]["actual"] is None
        assert all(fold["train_n"] and fold["calibration_n"] for fold in folds)
        bt = series["backtest"]
        assert bt["admitted"] is False and bt["trade_n"] > 0
        excluded = {p["time_ms"] for p in predictions if p["purged"]}
        assert excluded and len(predictions) - len(excluded) == bt["prediction_n"]
        assert not any(e["time_ms"] in excluded for e in bt["events"])
        assert bt["gross"] > bt["net"] > bt["double_net"]
        assert bt["trade_n"] == bt["counts"]["settled"]
        assert len(bt["events"]) == bt["signal_n"]
        assert bt["signal_n"] + bt["unavailable_n"] + bt["below_threshold_n"] == bt["prediction_n"]
    assert len(study["source_sha256"]) == 64
    json.dumps(data, allow_nan=False)
