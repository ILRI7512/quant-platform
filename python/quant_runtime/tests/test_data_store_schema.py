"""A2-1 Parquet schema and file-integrity tests."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quant_runtime.data.contract import bar_content_hash
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import (
    import_staging_file,
    parquet_schema,
    read_parquet_file,
    verify_parquet_file,
)

from store_helpers import BASE, bar, bars, paths, stage


def imported_file(tmp_path: Path) -> Path:
    items = [bar(BASE), bar(BASE + 60_000, close=2003.0)]
    staging = stage(tmp_path, items)
    result = import_staging_file(staging, root=tmp_path, timeframe="M1")
    return tmp_path / result.plans[0].path


def test_parquet_schema_is_exact() -> None:
    schema = parquet_schema()
    assert schema.names == [
        "schema_version",
        "source",
        "symbol",
        "timeframe",
        "timestamp",
        "close_time",
        "open",
        "high",
        "low",
        "close",
        "tick_volume",
        "real_volume",
        "spread_points",
        "synthetic",
        "ingest_time",
        "logical_hash",
    ]
    fields = {field.name: field for field in schema}
    assert fields["schema_version"].type == pa.uint16()
    assert fields["timestamp"].type == pa.timestamp("ms", tz="UTC")
    assert fields["close_time"].type == pa.timestamp("ms", tz="UTC")
    assert fields["ingest_time"].type == pa.timestamp("ms", tz="UTC")
    assert fields["spread_points"].type == pa.int32()
    assert fields["spread_points"].nullable
    assert fields["logical_hash"].type == pa.binary(32)


def test_required_columns_are_not_nullable() -> None:
    schema = parquet_schema()
    for name in schema.names:
        if name != "spread_points":
            assert not schema.field(name).nullable, name


def test_written_file_round_trips_utc_milliseconds_and_nulls(tmp_path: Path) -> None:
    items = [
        bar(BASE),
        bar(BASE + 60_000, close=2003.0),
    ]
    items[0] = dataclasses.replace(items[0], spread_points=None)
    staging = stage(tmp_path, items)
    import_staging_file(staging, root=tmp_path, timeframe="M1")

    result = verify_parquet_file(tmp_path / "market/exness-mt5/XAUUSDm/M1/v1/2026/2026-01.g0001.parquet")
    assert result["rows"] == 2
    assert result["month"] == "2026-01"
    assert result["generation"] == 1

    table = pq.read_table(result["file"])
    assert table.schema.remove_metadata().equals(parquet_schema())
    assert table.column("timestamp").type == pa.timestamp("ms", tz="UTC")
    assert table.column("spread_points").to_pylist() == [None, 20]
    assert table.column("synthetic").to_pylist() == [False, False]
    assert table.column("logical_hash").to_pylist() == [bar_content_hash(items[0]), bar_content_hash(items[1])]


def test_footer_metadata_is_complete(tmp_path: Path) -> None:
    staging = stage(tmp_path, bars(3))
    import_staging_file(staging, root=tmp_path, timeframe="M1")
    path = tmp_path / "market/exness-mt5/XAUUSDm/M1/v1/2026/2026-01.g0001.parquet"
    metadata = pq.read_metadata(path).metadata
    required = {
        b"quant.parquet_schema_version",
        b"quant.bar_schema_version",
        b"quant.source",
        b"quant.symbol",
        b"quant.timeframe",
        b"quant.month",
        b"quant.generation",
        b"quant.rows",
        b"quant.content_hash",
        b"quant.writer",
        b"quant.created_at",
    }
    assert required <= set(metadata)
    assert metadata[b"quant.source"] == b"exness-mt5"
    assert metadata[b"quant.symbol"] == b"XAUUSDm"
    assert metadata[b"quant.timeframe"] == b"M1"
    assert metadata[b"quant.month"] == b"2026-01"
    assert metadata[b"quant.generation"] == b"1"
    assert metadata[b"quant.rows"] == b"3"
    assert metadata[b"quant.parquet_schema_version"] == b"1"
    assert metadata[b"quant.bar_schema_version"] == b"1"
    assert metadata[b"quant.writer"]


def test_read_rejects_foreign_schema(tmp_path: Path) -> None:
    target = tmp_path / "foreign.parquet"
    table = pa.table(
        {
            "schema_version": pa.array([1], type=pa.uint16()),
            "timestamp": pa.array([BASE], type=pa.timestamp("us", tz="UTC")),
        }
    )
    pq.write_table(table, target)
    with pytest.raises(DataError) as excinfo:
        read_parquet_file(target)
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_read_rejects_missing_footer_metadata(tmp_path: Path) -> None:
    target = tmp_path / "nometa.parquet"
    items = bars(2)
    table = pa.Table.from_pylist(
        [
            {
                "schema_version": 1,
                "source": item.source,
                "symbol": item.symbol,
                "timeframe": item.timeframe,
                "timestamp": item.timestamp,
                "close_time": item.close_time,
                "open": item.open,
                "high": item.high,
                "low": item.low,
                "close": item.close,
                "tick_volume": item.tick_volume,
                "real_volume": item.real_volume,
                "spread_points": item.spread_points,
                "synthetic": item.synthetic,
                "ingest_time": item.ingest_time,
                "logical_hash": bar_content_hash(item),
            }
            for item in items
        ],
        schema=parquet_schema(),
    )
    pq.write_table(table, target)
    with pytest.raises(DataError) as excinfo:
        read_parquet_file(target)
    assert excinfo.value.code is DataErrorCode.FILE_INTEGRITY


def test_invalid_ohlc_staging_is_rejected(tmp_path: Path) -> None:
    bad = bar(BASE)
    bad = dataclasses.replace(bad, high=bad.low - 1.0)
    staging = stage(tmp_path, [bad])
    with pytest.raises(DataError) as excinfo:
        import_staging_file(staging, root=tmp_path, timeframe="M1")
    assert excinfo.value.code is DataErrorCode.STAGING_INCOMPLETE
    assert not paths(tmp_path).manifest_path.exists()
    assert not any(paths(tmp_path).dataset_dir.rglob("*.parquet"))


def test_synthetic_real_data_is_rejected(tmp_path: Path) -> None:
    item = bar(BASE)
    item = dataclasses.replace(item, synthetic=True)
    with pytest.raises(DataError) as excinfo:
        import_staging_file(stage(tmp_path, [item]), root=tmp_path, timeframe="M1")
    assert excinfo.value.code in {DataErrorCode.INVALID_BAR, DataErrorCode.STAGING_INCOMPLETE}


def test_manifest_json_is_valid_utf8(tmp_path: Path) -> None:
    import_staging_file(stage(tmp_path, bars(2)), root=tmp_path, timeframe="M1")
    raw = paths(tmp_path).manifest_path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    assert payload["manifest_schema_version"] == 1
    assert payload["bar_schema_version"] == 1
