"""Deterministic trading-calendar fixtures for A2-3.1 tests.

These fixtures are synthetic. They are never a broker calendar and must not be
used as evidence of real Exness XAUUSDm trading hours.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def calendar_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "calendar_schema_version": 1,
        "source_name": "test-fixture",
        "source_reference": "python/quant_runtime/tests/calendar_helpers.py",
        "instrument": "XAUUSDm",
        "timezone": "UTC",
        "calendar_version": "2026.1",
        "effective_from": "2026-01-01",
        "effective_to": "2026-12-31",
        "retrieved_at": "2026-01-01T00:00:00Z",
        "verification_status": "VERIFIED",
        "verification_notes": "deterministic test fixture; not a broker calendar",
        "weekly_sessions": [
            {"weekday": weekday, "start": "00:00", "end": "24:00"}
            for weekday in range(1, 6)
        ],
        "holidays": [],
    }
    payload.update(overrides)
    return payload


def write_calendar(
    directory: Path,
    *,
    name: str = "calendar.json",
    **overrides: Any,
) -> Path:
    target = directory / name
    target.write_text(
        json.dumps(calendar_payload(**overrides), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return target


def weekday_sessions(start: str = "00:00", end: str = "24:00") -> list[dict[str, object]]:
    return [
        {"weekday": weekday, "start": start, "end": end}
        for weekday in range(1, 6)
    ]
