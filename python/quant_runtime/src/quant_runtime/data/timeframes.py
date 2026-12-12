"""Timeframe constants and UTC boundary rules for M4-A.

Only the five timeframes M4-A reads are defined. A number is never accepted as a
timeframe on the wire; the name is the contract, and the MT5 numeric enum value
is an adapter detail.
"""

from __future__ import annotations

from dataclasses import dataclass

MINUTE_MS = 60_000
DAY_MS = 86_400_000


@dataclass(frozen=True)
class TimeframeSpec:
    name: str
    duration_ms: int
    mt5_value: int


# MetaTrader5 TIMEFRAME_* enum values are not minutes for H1/H4. They are kept
# here so the wire contract stays names while the child passes the exact enum.
TIMEFRAMES: dict[str, TimeframeSpec] = {
    "M1": TimeframeSpec("M1", MINUTE_MS, 1),
    "M5": TimeframeSpec("M5", 5 * MINUTE_MS, 5),
    "M15": TimeframeSpec("M15", 15 * MINUTE_MS, 15),
    "H1": TimeframeSpec("H1", 60 * MINUTE_MS, 16_385),
    "H4": TimeframeSpec("H4", 4 * 60 * MINUTE_MS, 16_388),
}
TIMEFRAME_ORDER: tuple[str, ...] = ("M1", "M5", "M15", "H1", "H4")


def parse_timeframe(value: str) -> TimeframeSpec:
    """Returns the spec for value or raises KeyError.

    The caller maps this to a DataError so the message is stable.
    """
    try:
        return TIMEFRAMES[value]
    except KeyError as exc:
        raise KeyError(
            f"unsupported timeframe {value!r}; expected one of {', '.join(TIMEFRAME_ORDER)}"
        ) from exc


def timeframe_ms(value: str) -> int:
    return parse_timeframe(value).duration_ms


def mt5_value(value: str) -> int:
    return parse_timeframe(value).mt5_value


def is_aligned(timestamp_ms: int, timeframe: str) -> bool:
    """True when timestamp_ms sits exactly on a UTC timeframe boundary.

    All five M4-A timeframes divide a UTC day, so alignment does not need a
    session calendar. That is a property of the timeframe, not a claim about
    when Exness actually trades.
    """
    duration = timeframe_ms(timeframe)
    return timestamp_ms % duration == 0


def close_time_ms(timestamp_ms: int, timeframe: str) -> int:
    """The exclusive close boundary of a bar.

    A 23:59 M1 bar opens at 23:59 and closes at 00:00 the next UTC day. That is
    normal and must not be rejected as a day-boundary error.
    """
    return timestamp_ms + timeframe_ms(timeframe)


def floor_to_timeframe(timestamp_ms: int, timeframe: str) -> int:
    duration = timeframe_ms(timeframe)
    return (timestamp_ms // duration) * duration
