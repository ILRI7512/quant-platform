"""Build the local, deterministic demo. No user-supplied data or trading interfaces."""
import hashlib
import json
from pathlib import Path
import sys

from .backtest import backtest_horizon
from .data.replay import _demo
from .forecast import forecast_horizon

# Fixed before evaluation. Hypothetical round-trip price units per unit held.
_COSTS = {"spread": 0.20, "slippage": 0.10, "commission": 0.05, "swap": 0.15}


def build_experiment() -> dict:
    snapshot = json.loads(_demo())
    payload = json.loads(snapshot["payload"])
    if payload["kind"] != "demo":
        raise ValueError("only the isolated synthetic fixture is eligible")
    rows = [(r[0], r[1], r[4]) for r in payload["series"]["M1"]["rows"]]
    series = []
    for horizon in (5, 15, 30):
        result = forecast_horizon(rows, horizon=horizon, origin_ms=payload["from"])
        # The purge calendar is frozen before observing outcomes. Neither the
        # realized label nor the availability of a future fill enters selection.
        signals = [
            {key: p[key] for key in ("time_ms", "due_ms", "p_up")}
            for p in result["predictions"] if not p["purged"]
        ]
        result["backtest"] = backtest_horizon(rows, signals, horizon=horizon, **_COSTS)
        series.append(result)
    source = hashlib.sha256()
    for name in ("experiment.py", "forecast.py", "backtest.py", "research.py", "data/replay.py"):
        source.update((Path(__file__).parent / name).read_text(encoding="utf-8").encode())
    study = {
        "version": "v0.2-forecast-v0.3-offline.1",
        "model": "empirical-m1-m5-1",
        "source_sha256": source.hexdigest(),
        "sha256": snapshot["sha256"],
        "from": payload["from"], "to": payload["to"],
        "synthetic": True, "seed": 20261129,
        "series": series,
    }
    return {"snapshot": snapshot, "study": study}


if __name__ == "__main__":
    encoded = json.dumps(build_experiment(), allow_nan=False, separators=(",", ":"))
    sys.stdout.buffer.write(encoded.encode("utf-8") + b"\n")
