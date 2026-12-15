"""Exact UTC milliseconds for quality reports, separate from the v1 Bar codec."""

import re
from datetime import UTC, datetime, timedelta

from quant_runtime.data.errors import DataError, DataErrorCode

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)
_MIN_MS = (datetime.min.replace(tzinfo=UTC) - _EPOCH) // _MS
_MAX_MS = (datetime.max.replace(tzinfo=UTC) - _EPOCH) // _MS

# Keep basic and extended ISO dates/times for report and list. Check fractions
# and offset fields before fromisoformat can truncate or normalize them.
_BOUND = re.compile(
    r"""
    \d{4} (?: -\d{2}-\d{2} | \d{4} | -W\d{2}-\d | W\d{3} )  # Calendar or ISO week date
    [Tt ] (?: [01]\d | 2[0-3] )
    (?:
        :?\d{2}                                              # Minutes only
      | (?: :\d{2}:\d{2} | \d{4} ) (?: [.,]\d{1,3}0* )?      # Minutes and seconds
    )?
    (?: Z | [+-](?: [01]\d | 2[0-3] ) (?: :?[0-5]\d )? )
    """,
    re.ASCII | re.VERBOSE,
)


def validate_quality_ms(ms: int) -> int:
    """Require an integer millisecond within the four-digit UTC year range."""
    if isinstance(ms, bool) or not isinstance(ms, int) or not _MIN_MS <= ms <= _MAX_MS:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "expected integer UTC milliseconds in years 0001-9999"
        )
    return ms


def quality_utc_datetime(ms: int) -> datetime:
    return _EPOCH + timedelta(milliseconds=validate_quality_ms(ms))


def quality_iso_utc(ms: int) -> str:
    return quality_utc_datetime(ms).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def quality_epoch_ms(value: datetime) -> int:
    """Subtract the UTC epoch directly, including the actual offset at this instant."""
    if value.utcoffset() is None:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected an explicit UTC offset")
    ms, remainder = divmod(value - _EPOCH, _MS)
    if remainder:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "expected whole UTC milliseconds")
    return validate_quality_ms(ms)


def parse_quality_utc_ms(text: str) -> int:
    """Parse an explicit ISO offset and check the resulting UTC year too."""
    if not isinstance(text, str) or not _BOUND.fullmatch(text.strip()):
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "expected ISO date and time with Z or +/-HH:MM and whole milliseconds",
        )
    try:
        value = datetime.fromisoformat(text.strip())
    except (ValueError, OverflowError):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "invalid UTC bound") from None
    return quality_epoch_ms(value)
