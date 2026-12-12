"""Bar schema version 1: validation, hashing, revisions and staging parse."""

from __future__ import annotations

import math

import pytest

from quant_runtime.data.contract import (
    SCHEMA_VERSION,
    SOURCE,
    SUPPORTED_SYMBOL,
    Bar,
    bar_content_hash,
    bar_content_hex,
    bar_from_json_dict,
    dataset_content_hash,
    merge_bars,
    normalize_rates,
    parse_utc_ms,
    reingest,
    revision_to_dict,
    strict_sorted_unique,
)
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.timeframes import TIMEFRAME_ORDER, close_time_ms

BASE = 1_704_067_200_000  # 2024-01-01T00:00:00Z
MINUTE = 60_000


def row(timestamp: int = BASE // 1000, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "time": timestamp,
        "open": 2000.0,
        "high": 2002.0,
        "low": 1998.0,
        "close": 2001.0,
        "tick_volume": 12,
        "real_volume": 3,
        "spread": 20,
    }
    payload.update(overrides)
    return payload


def one_bar(timestamp: int = BASE, **overrides: object) -> Bar:
    values: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE,
        "symbol": SUPPORTED_SYMBOL,
        "timeframe": "M1",
        "timestamp": timestamp,
        "close_time": timestamp + MINUTE,
        "open": 2000.0,
        "high": 2002.0,
        "low": 1998.0,
        "close": 2001.0,
        "tick_volume": 12,
        "real_volume": 3,
        "spread_points": 20,
        "synthetic": False,
        "ingest_time": BASE + 10 * MINUTE,
    }
    values.update(overrides)
    return Bar(**values)  # type: ignore[arg-type]


class TestTimeRules:
    @pytest.mark.parametrize("timeframe", TIMEFRAME_ORDER)
    def test_five_timeframes_accept_aligned_utc_open(self, timeframe: str) -> None:
        normalized = normalize_rates([row()], symbol="XAUUSDm", timeframe=timeframe, ingest_time=BASE)
        assert len(normalized) == 1
        assert normalized[0].close_time == close_time_ms(BASE, timeframe)

    def test_a_2359_m1_bar_closes_at_midnight(self) -> None:
        timestamp = BASE + 23 * 60 * MINUTE + 59 * MINUTE
        normalized = normalize_rates([row(timestamp // 1000)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE)
        assert normalized[0].close_time == timestamp + MINUTE
        assert normalized[0].close_time % 86_400_000 == 0

    def test_unaligned_open_is_rejected(self) -> None:
        with pytest.raises(DataError) as exc:
            normalize_rates(
                [row(BASE // 1000 + 30)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )
        assert exc.value.code is DataErrorCode.INVALID_BAR

    def test_naive_timestamp_is_not_assumed_to_be_utc(self) -> None:
        with pytest.raises(DataError) as exc:
            parse_utc_ms("2024-01-01T00:00:00")
        assert exc.value.code is DataErrorCode.INVALID_ARGUMENT
        assert parse_utc_ms("2024-01-01T00:00:00Z") == BASE


class TestValidation:
    @pytest.mark.parametrize("field", ["open", "high", "low", "close"])
    def test_non_positive_prices_are_rejected(self, field: str) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(**{field: 0.0})], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_non_finite_prices_are_rejected(self, value: float) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(open=value)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    def test_high_below_open_is_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(high=1999.0)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    def test_low_above_close_is_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(low=2001.5)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    def test_high_below_low_is_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(high=1999.0, low=2000.0)],
                symbol="XAUUSDm",
                timeframe="M1",
                ingest_time=BASE,
            )

    def test_negative_volumes_are_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(tick_volume=-1)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    def test_negative_spread_is_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row(spread=-1)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
            )

    def test_null_spread_is_accepted(self) -> None:
        normalized = normalize_rates(
            [row(spread=None)], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
        )
        assert normalized[0].spread_points is None

    def test_close_time_mismatch_is_rejected(self) -> None:
        with pytest.raises(DataError):
            from quant_runtime.data.contract import validate_bar

            validate_bar(one_bar(close_time=BASE + 1))

    def test_wrong_schema_version_is_a_schema_error(self) -> None:
        from quant_runtime.data.contract import validate_bar

        with pytest.raises(DataError) as exc:
            validate_bar(one_bar(schema_version=2))
        assert exc.value.code is DataErrorCode.SCHEMA_MISMATCH

    def test_other_symbol_is_rejected(self) -> None:
        with pytest.raises(DataError):
            normalize_rates(
                [row()], symbol="EURUSD", timeframe="M1", ingest_time=BASE
            )

    def test_missing_required_field_is_a_schema_error(self) -> None:
        payload = row()
        del payload["real_volume"]
        with pytest.raises(DataError) as exc:
            normalize_rates([payload], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE)
        assert exc.value.code is DataErrorCode.SCHEMA_MISMATCH


class TestDuplicatesAndOrder:
    def test_identical_duplicate_is_collapsed(self) -> None:
        bars = normalize_rates(
            [row(), row()], symbol="XAUUSDm", timeframe="M1", ingest_time=BASE
        )
        assert len(bars) == 1

    def test_conflicting_duplicate_is_rejected(self) -> None:
        with pytest.raises(DataError) as exc:
            normalize_rates(
                [row(), row(close=2001.5)],
                symbol="XAUUSDm",
                timeframe="M1",
                ingest_time=BASE,
            )
        assert exc.value.code is DataErrorCode.INVALID_BAR

    def test_input_is_sorted_by_timestamp(self) -> None:
        bars = normalize_rates(
            [row(BASE // 1000 + 120), row(BASE // 1000), row(BASE // 1000 + 60)],
            symbol="XAUUSDm",
            timeframe="M1",
            ingest_time=BASE,
        )
        assert [bar.timestamp for bar in bars] == [BASE, BASE + MINUTE, BASE + 2 * MINUTE]

    def test_strict_sorted_unique_rejects_a_duplicate(self) -> None:
        with pytest.raises(DataError):
            strict_sorted_unique([one_bar(), one_bar()])


class TestLogicalHash:
    def test_ingest_time_does_not_change_bar_or_dataset_hash(self) -> None:
        bar = one_bar()
        later = reingest([bar], bar.ingest_time + 999_999)[0]
        assert bar_content_hash(bar) == bar_content_hash(later)
        assert dataset_content_hash([bar]) == dataset_content_hash([later])

    def test_price_change_changes_the_hash(self) -> None:
        assert bar_content_hash(one_bar()) != bar_content_hash(one_bar(close=2001.5))

    def test_spread_presence_is_part_of_the_hash(self) -> None:
        assert bar_content_hash(one_bar(spread_points=None)) != bar_content_hash(one_bar())

    def test_pagination_order_does_not_change_dataset_hash(self) -> None:
        bars = (one_bar(BASE), one_bar(BASE + MINUTE))
        assert dataset_content_hash(bars) == dataset_content_hash(tuple(reversed(bars)))

    def test_empty_dataset_hash_is_stable(self) -> None:
        assert dataset_content_hash(()) == dataset_content_hash([])
        assert dataset_content_hash(()).startswith("sha256:")


class TestMerge:
    def test_identical_reingest_is_idempotent_and_keeps_ingest_time(self) -> None:
        first = one_bar(ingest_time=BASE + 1)
        second = one_bar(ingest_time=BASE + 2)
        result = merge_bars([first], [second])
        assert result.bars == (first,)
        assert result.inserted == 0
        assert result.unchanged == 1
        assert result.revisions == ()

    def test_changed_row_is_a_revision_not_a_silent_overwrite(self) -> None:
        first = one_bar(close=2001.0)
        revised = one_bar(close=2001.5)
        result = merge_bars([first], [revised])
        assert result.bars == (revised,)
        assert result.revised == 1
        revision = result.revisions[0]
        assert revision.fields == ("close",)
        assert revision.key == first.key
        assert revision.previous == first
        assert revision.current == revised
        assert revision.previous_hash == bar_content_hex(first)
        assert revision.new_hash == bar_content_hex(revised)
        payload = revision_to_dict(revision)
        assert payload["fields"] == ["close"]
        assert payload["previous_hash"] == revision.previous_hash
        assert payload["new_hash"] == revision.new_hash
        assert payload["previous"] == first.to_json_dict()
        assert payload["new"] == revised.to_json_dict()

    def test_ingest_time_alone_is_not_a_revision(self) -> None:
        first = one_bar(ingest_time=BASE + 1)
        later = one_bar(ingest_time=BASE + 2)
        result = merge_bars([first], [later])
        assert result.revisions == ()
        assert result.unchanged == 1
        assert result.bars == (first,)

    def test_merge_does_not_mutate_the_existing_sequence(self) -> None:
        existing = [one_bar()]
        incoming = [one_bar(BASE + MINUTE)]
        merge_bars(existing, incoming)
        assert existing == [one_bar()]


class TestStagingParse:
    def test_json_roundtrip(self) -> None:
        bar = one_bar()
        parsed = bar_from_json_dict(bar.to_json_dict())
        assert parsed == bar

    def test_missing_field_is_incomplete(self) -> None:
        payload = one_bar().to_json_dict()
        del payload["close"]
        with pytest.raises(DataError) as exc:
            bar_from_json_dict(payload)
        assert exc.value.code is DataErrorCode.STAGING_INCOMPLETE

    def test_tampered_value_is_rejected_by_validation(self) -> None:
        payload = one_bar().to_json_dict()
        payload["high"] = 1.0
        with pytest.raises(DataError):
            bar_from_json_dict(payload)
