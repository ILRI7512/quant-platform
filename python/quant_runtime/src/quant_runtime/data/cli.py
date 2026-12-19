"""quant-data: M4-A1 market data and A2 authoritative store commands.

There is no order, position, account or history command. doctor/ranges never
write. backfill/update write NDJSON staging and can enter the Parquet store only
through the explicit import/commit path. cleanup is dry-run unless --apply;
lock recover and recover --apply are explicit operator actions.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from bisect import bisect_left
from dataclasses import asdict
from operator import attrgetter
from pathlib import Path
from typing import NoReturn, Sequence

from quant_runtime.broker.mt5 import Mt5Client
from quant_runtime.data.backfill import DEFAULT_PAGE_SPAN_MS, classify_empty, collect_range, now_ms
from quant_runtime.data.calendar import load_calendar, unavailable_calendar
from quant_runtime.data.contract import (
    SOURCE,
    SUPPORTED_SYMBOL,
    iso_utc,
    merge_bars,
    parse_utc_ms,
    revision_to_dict,
)
from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.quality import (
    QUALITY_RULE_VERSION,
    QUALITY_STATUSES,
    build_quality_report,
    resolve_cross_pairs,
)
from quant_runtime.data.quality_reports import (
    compare_quality_reports,
    generate_and_persist_quality_report,
    get_quality_report,
    list_quality_reports,
    verify_quality_reports,
)
from quant_runtime.data.quality_time import parse_quality_utc_ms, quality_iso_utc
from quant_runtime.data.staging import (
    StagingSelection,
    default_data_root,
    read_staging,
    select_latest_staging,
    stage_bars,
)
from quant_runtime.data.store import (
    StorePaths,
    dataset_status,
    import_staging_file,
    load_validated_store,
    read_manifest,
    validate_manifest_files,
    verify_dataset,
    verify_parquet_file,
)
from quant_runtime.data.store_maintenance import (
    cleanup_store,
    inspect_lock,
    inspect_recovery,
    recover_lock,
    recover_store,
)
from quant_runtime.data.timeframes import DAY_MS, TIMEFRAME_ORDER, timeframe_ms


def _print_payload(payload: object, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=True, default=str))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=True, default=str))


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="emit JSON (the default shape)")
    parser.add_argument(
        "--root",
        type=Path,
        default=default_data_root(),
        help="data root; staging lives under <root>/staging (default: %(default)s)",
    )
    parser.add_argument(
        "--terminal",
        default=None,
        help="optional MetaTrader5 terminal executable path passed to initialize(path)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="hard per-child timeout in seconds (default: %(default)s)",
    )


def _add_fetch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--page-span-days", type=int, help="maximum days per MT5 page (default: 7)")
    parser.add_argument(
        "--page-span-hours", type=int,
        help="positive hours per MT5 page, mutually exclusive with --page-span-days",
    )
    # Before hours were added, every prefix from --p to --page-span- meant days.
    prefix = "--page-span-"
    parser.add_argument(
        *(prefix[:n] for n in range(3, len(prefix) + 1)),
        dest="page_span_days", type=int, default=argparse.SUPPRESS, help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--no-range-probe", action="store_true",
        help="skip extra history boundary queries on an empty result, including during dry-run",
    )


def _page_span_ms(args: argparse.Namespace) -> int:
    if args.page_span_hours is not None:
        if args.page_span_days is not None:
            raise DataError(
                DataErrorCode.INVALID_ARGUMENT, "choose either --page-span-days or --page-span-hours"
            )
        span = args.page_span_hours * 3_600_000
    elif args.page_span_days is not None:
        span = args.page_span_days * DAY_MS
    else:
        return DEFAULT_PAGE_SPAN_MS
    if span <= 0:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "page span must be positive")
    return span


class _DataArgumentParser(argparse.ArgumentParser):
    """Route syntax errors through the same handler as other Store errors."""

    def error(self, message: str) -> NoReturn:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, message)


def _parser(*, data_errors: bool = False) -> argparse.ArgumentParser:
    parser_type = _DataArgumentParser if data_errors else argparse.ArgumentParser
    parser = parser_type(
        prog="quant-data",
        description=(
            "M4-A1 XAUUSDm market-data and M4-A2 authoritative store commands "
            "(no trading surface)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="inspect terminal, symbol and version; writes nothing")
    _add_common(doctor)

    ranges = sub.add_parser("ranges", help="show latest/oldest bar per timeframe; writes nothing")
    _add_common(ranges)

    backfill = sub.add_parser("backfill", help="fetch a UTC range into NDJSON staging")
    _add_common(backfill)
    backfill.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    backfill.add_argument("--from", dest="from_text", required=True, help="UTC ISO start")
    backfill.add_argument("--to", dest="to_text", required=True, help="UTC ISO end")
    _add_fetch_options(backfill)
    backfill.add_argument(
        "--store",
        action="store_true",
        help="import the complete staging batch into the authoritative Parquet store",
    )

    update = sub.add_parser(
        "update",
        help="fetch into staging and update the Store only when a manifest exists",
    )
    _add_common(update)
    update.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    update.add_argument("--from", dest="from_text", default=None, help="UTC ISO start override")
    update.add_argument("--to", dest="to_text", default=None, help="UTC ISO end (default: now)")
    _add_fetch_options(update)
    update.add_argument(
        "--dry-run", action="store_true",
        help="fetch from MT5 and plan without writing staging or Store data",
    )

    import_store = sub.add_parser(
        "import", help="import a complete A1 staging file into the Parquet store"
    )
    _add_common(import_store)
    import_store.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    import_store.add_argument("--staging", type=Path, required=True, help="A1 NDJSON staging file")
    import_store.add_argument("--source", default=SOURCE)
    import_store.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    import_store.add_argument(
        "--dry-run", action="store_true", help="validate and plan without writing or locking"
    )

    status = sub.add_parser("status", help="show the authoritative manifest state")
    _add_common(status)
    status.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    status.add_argument("--source", default=SOURCE)
    status.add_argument("--symbol", default=SUPPORTED_SYMBOL)

    bound_format = "YYYY-MM-DDTHH:MM:SS[.sss] with Z or ±HH:MM, whole milliseconds"
    inspect = sub.add_parser(
        "inspect", help="read committed bars with file-relative, zero-based row locators",
        description="Validate one committed timeframe and return bars in ascending open time.",
        allow_abbrev=False,
    )
    inspect.add_argument(
        "--root", default=str(default_data_root()), help="Store root (QUANT_DATA_ROOT or data)"
    )
    inspect.add_argument("--source", choices=[SOURCE], default=SOURCE)
    inspect.add_argument("--symbol", choices=[SUPPORTED_SYMBOL], default=SUPPORTED_SYMBOL)
    inspect.add_argument("--timeframe", choices=TIMEFRAME_ORDER, action="append", required=True)
    inspect.add_argument("--from", dest="from_text", help=f"inclusive open time, {bound_format}")
    inspect.add_argument("--to", dest="to_text", help=f"exclusive open time, {bound_format}")
    inspect.add_argument(
        "--limit", type=int, default=100, help="positive row limit (default: %(default)s)"
    )
    inspect.add_argument("--json", action="store_true", help="emit JSON including syntax errors")

    verify = sub.add_parser("verify", help="verify the dataset or one Parquet file")
    _add_common(verify)
    verify.add_argument("--timeframe", choices=TIMEFRAME_ORDER, default=None)
    verify.add_argument("--source", default=SOURCE)
    verify.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    verify.add_argument("--file", type=Path, default=None, help="verify one Parquet file")
    verify.add_argument("--month", default=None, help="expected YYYY-MM for --file")

    for command in (status, verify):
        # --r abbreviated --root before --report-id was added.
        command.add_argument(
            "--r", dest="root", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS
        )
        binding = command.add_argument_group("read-only quality binding")
        binding.add_argument(
            "--quality",
            action="store_true",
            help=(
                "check a historical report against current inputs using --timeframe "
                "and --report-id. Strict verification succeeds only on MATCH."
            ),
        )
        binding.add_argument("--report-id", help="persisted report ID for --quality")
        binding.add_argument(
            "--calendar", type=Path, help="current trading-calendar JSON for --quality"
        )

    cleanup = sub.add_parser(
        "cleanup", help="inspect or explicitly delete unreferenced store artefacts"
    )
    _add_common(cleanup)
    cleanup.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    cleanup.add_argument("--source", default=SOURCE)
    cleanup.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    cleanup_mode = cleanup.add_mutually_exclusive_group()
    cleanup_mode.add_argument(
        "--dry-run", action="store_true", help="report candidates without deleting (default)"
    )
    cleanup_mode.add_argument(
        "--apply", action="store_true", help="delete the reported candidates"
    )
    cleanup.add_argument(
        "--include-corrupt",
        action="store_true",
        help="also delete unreferenced corrupt generations/revisions",
    )

    quality = sub.add_parser(
        "quality", help="data quality report; only --persist writes a report file"
    )
    quality_sub = quality.add_subparsers(dest="quality_command", required=True)
    early = quality_sub.add_parser(
        "early-history",
        help="diagnose the first 20 bars of each timeframe without writing a report",
        allow_abbrev=False,
    )
    early.add_argument(
        "--all-timeframes", action="store_true", required=True,
        help="read all committed months and revisions for M1, M5, M15, H1 and H4",
    )
    early.add_argument("--root", required=True, help="explicit Store root")
    early.add_argument("--source", choices=[SOURCE], default=SOURCE)
    early.add_argument("--symbol", choices=[SUPPORTED_SYMBOL], default=SUPPORTED_SYMBOL)
    early.add_argument("--from", dest="from_text", help=f"inclusive start, {bound_format}")
    early.add_argument("--to", dest="to_text", help=f"exclusive end, {bound_format}")
    early.add_argument("--json", action="store_true", help="emit JSON including syntax errors")

    quality_report = quality_sub.add_parser(
        "report", help="evaluate one UTC range; --persist writes an immutable report"
    )
    _add_common(quality_report)
    quality_report.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    quality_report.add_argument("--source", default=SOURCE)
    quality_report.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    quality_report.add_argument("--from", dest="from_text", help=f"inclusive start, {bound_format}")
    quality_report.add_argument("--to", dest="to_text", help=f"exclusive end, {bound_format}")
    quality_report.add_argument(
        "--calendar",
        type=Path,
        default=None,
        help="verified/provisional trading-calendar JSON; omitted means UNAVAILABLE",
    )
    quality_report.add_argument(
        "--cross-timeframe",
        dest="cross_timeframes",
        action="append",
        metavar="{" + ",".join(TIMEFRAME_ORDER) + "}",
        default=[],
        help="explicit cross-timeframe check; repeatable",
    )
    quality_report.add_argument(
        "--no-auto-cross",
        action="store_true",
        help="do not add the default M1 cross-check for a higher timeframe",
    )
    quality_report.add_argument(
        "--rule-version", default=QUALITY_RULE_VERSION,
        help="v1 rule label only; does not switch the running engine",
    )
    quality_report.add_argument(
        "--persist",
        action="store_true",
        help="write an immutable report under <root>/quality-reports (default: read-only)",
    )

    quality_list = quality_sub.add_parser(
        "list", help="list persisted quality reports with optional filters"
    )
    _add_common(quality_list)
    quality_list.add_argument("--source", default=None)
    quality_list.add_argument("--symbol", default=None)
    quality_list.add_argument("--timeframe", default=None, choices=TIMEFRAME_ORDER)
    quality_list.add_argument(
        "--from", dest="from_text", help=f"filter by requested range start, {bound_format}"
    )
    quality_list.add_argument(
        "--to", dest="to_text", help=f"filter by requested range end, {bound_format}"
    )
    quality_list.add_argument(
        "--created-from", help=f"created at or after, {bound_format}"
    )
    quality_list.add_argument(
        "--created-to", help=f"created before, {bound_format}"
    )
    quality_list.add_argument(
        "--status", dest="quality_status", default=None, choices=QUALITY_STATUSES
    )
    quality_list.add_argument("--limit", type=int, default=100)
    quality_list.add_argument("--offset", type=int, default=0)

    quality_show = quality_sub.add_parser("show", help="show and verify one report")
    _add_common(quality_show)
    quality_show.add_argument("--report-id", required=True)
    quality_show.add_argument("--source", default=None)
    quality_show.add_argument("--symbol", default=None)
    quality_show.add_argument("--timeframe", default=None, choices=TIMEFRAME_ORDER)

    quality_verify = quality_sub.add_parser(
        "verify", help="verify one report or every persisted report"
    )
    _add_common(quality_verify)
    quality_verify.add_argument("--report-id", default=None)
    quality_verify.add_argument("--source", default=None)
    quality_verify.add_argument("--symbol", default=None)
    quality_verify.add_argument("--timeframe", default=None, choices=TIMEFRAME_ORDER)

    quality_compare = quality_sub.add_parser(
        "compare", help="compare two reports; incompatible reports are NOT_COMPARABLE"
    )
    _add_common(quality_compare)
    quality_compare.add_argument("--base", dest="base_id", required=True)
    quality_compare.add_argument("--target", dest="target_id", required=True)
    quality_compare.add_argument("--source", default=None)
    quality_compare.add_argument("--symbol", default=None)
    quality_compare.add_argument("--timeframe", default=None, choices=TIMEFRAME_ORDER)

    lock = sub.add_parser("lock", help="inspect or explicitly recover the write lock")
    lock_sub = lock.add_subparsers(dest="lock_command", required=True)
    lock_inspect = lock_sub.add_parser("inspect", help="report the lock holder; changes nothing")
    _add_common(lock_inspect)
    lock_inspect.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    lock_inspect.add_argument("--source", default=SOURCE)
    lock_inspect.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    lock_inspect.add_argument("--min-age-seconds", type=int, default=60)
    lock_recover = lock_sub.add_parser(
        "recover", help="recover one confirmed stale lock; never touches a new holder"
    )
    _add_common(lock_recover)
    lock_recover.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    lock_recover.add_argument("--source", default=SOURCE)
    lock_recover.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    lock_recover.add_argument("--confirm-token", required=True)
    lock_recover.add_argument("--min-age-seconds", type=int, default=60)

    recover = sub.add_parser(
        "recover", help="inspect or apply a manifest-authoritative crash recovery"
    )
    _add_common(recover)
    recover.add_argument("--timeframe", required=True, choices=TIMEFRAME_ORDER)
    recover.add_argument("--source", default=SOURCE)
    recover.add_argument("--symbol", default=SUPPORTED_SYMBOL)
    recover_mode = recover.add_mutually_exclusive_group()
    recover_mode.add_argument("--dry-run", action="store_true", help="report; changes nothing")
    recover_mode.add_argument("--report", action="store_true", help="report and optionally save")
    recover_mode.add_argument("--apply", action="store_true", help="apply a proven safe recovery")
    recover.add_argument(
        "--confirm",
        action="store_true",
        help="required with --apply; confirms the explicitly scoped dataset",
    )
    recover.add_argument(
        "--report-path", type=Path, default=None, help="write the --report JSON here"
    )
    return parser


def _client(args: argparse.Namespace) -> Mt5Client:
    if not 0 < args.timeout <= 3600:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "timeout must be in (0, 3600] seconds")
    return Mt5Client(terminal_path=args.terminal, timeout_s=args.timeout)


def _doctor(args: argparse.Namespace) -> int:
    payload = _client(args).doctor()
    if payload.get("symbol") is None:
        raise DataError(
            DataErrorCode.SYMBOL_NOT_FOUND, f"symbol {SUPPORTED_SYMBOL!r} is not available"
        )
    _print_payload(payload, args.json)
    return 0


def _ranges(args: argparse.Namespace) -> int:
    payload = _client(args).ranges()
    _print_payload(payload, args.json)
    return 0


def _classify(
    args: argparse.Namespace,
    client: Mt5Client,
    fetch: object,
    start: int,
    end: int,
) -> str:
    oldest_ms: int | None = None
    latest_ms: int | None = None
    if not args.no_range_probe and getattr(fetch, "empty", False):
        # Bounds turn "empty" into an honest history/source diagnosis. This is a
        # read-only extra probe and only runs for an empty range.
        try:
            ranges = client.ranges()
            entry = ranges["timeframes"][args.timeframe]  # type: ignore[index]
            oldest = entry.get("oldest")  # type: ignore[union-attr]
            latest = entry.get("latest")  # type: ignore[union-attr]
            if isinstance(oldest, dict) and isinstance(oldest.get("time"), int):
                oldest_ms = int(oldest["time"]) * 1000
            if isinstance(latest, dict) and isinstance(latest.get("time"), int):
                latest_ms = int(latest["time"]) * 1000
        except (DataError, KeyError, TypeError, AttributeError):
            pass
    return classify_empty(
        fetch,  # type: ignore[arg-type]
        from_ms=start,
        to_ms=end,
        timeframe=args.timeframe,
        oldest_ms=oldest_ms,
        latest_ms=latest_ms,
    )


def _stage(args: argparse.Namespace, bars: object, start: int, end: int) -> Path:
    return stage_bars(
        bars,  # type: ignore[arg-type]
        root=args.root,
        timeframe=args.timeframe,
        requested_from=start,
        requested_to=end,
    )


def _selection_payload(selection: StagingSelection) -> dict[str, object]:
    return {
        "path": str(selection.path),
        "last_timestamp": iso_utc(selection.last_timestamp),
        "requested_to": iso_utc(selection.requested_to) if selection.requested_to else None,
        "basis": selection.basis,
        "candidates": [
            {
                "path": str(candidate.path),
                "complete": candidate.complete,
                "bars": candidate.bars,
                "last_timestamp": iso_utc(candidate.last_timestamp)
                if candidate.last_timestamp is not None
                else None,
                "requested_to": iso_utc(candidate.requested_to)
                if candidate.requested_to is not None
                else None,
                "reason": candidate.reason,
            }
            for candidate in selection.candidates
        ],
    }


def _backfill(args: argparse.Namespace) -> int:
    start = parse_utc_ms(args.from_text)
    end = parse_utc_ms(args.to_text)
    page_span_ms = _page_span_ms(args)
    client = _client(args)
    fetch = collect_range(
        client,
        timeframe=args.timeframe,
        start_ms=start,
        end_ms=end,
        page_span_ms=page_span_ms,
    )
    path = _stage(args, fetch.bars, start, end)
    store_import = None
    if args.store and fetch.bars:
        store_import = import_staging_file(
            path,
            root=args.root,
            timeframe=args.timeframe,
            source=SOURCE,
            symbol=SUPPORTED_SYMBOL,
            command="backfill",
        ).as_dict()
    payload = {
        "status": "empty_result" if fetch.empty else "ok",
        "classification": _classify(args, client, fetch, start, end),
        "bars": len(fetch.bars),
        "pages": fetch.pages,
        "empty_pages": fetch.empty_pages,
        "inserted": fetch.inserted,
        "unchanged": fetch.unchanged,
        "revisions": fetch.revisions,
        "first": fetch.bars[0].to_json_dict()["timestamp"] if fetch.bars else None,
        "last": fetch.bars[-1].to_json_dict()["timestamp"] if fetch.bars else None,
        "staging": str(path),
        "store_import": store_import,
    }
    _print_payload(payload, args.json)
    return 4 if fetch.empty else 0


def _update(args: argparse.Namespace) -> int:
    page_span_ms = _page_span_ms(args)
    end = now_ms() if args.to_text is None else parse_utc_ms(args.to_text)
    paths = StorePaths(
        root=args.root,
        source=SOURCE,
        symbol=SUPPORTED_SYMBOL,
        timeframe=args.timeframe,
    )
    manifest = read_manifest(paths.dataset_dir, required=False)
    selection: StagingSelection | None = None
    store_bars = ()
    authoritative = False
    if manifest is not None:
        validated = validate_manifest_files(paths, manifest)
        store_bars = validated.bars
        authoritative = True
        if not store_bars:
            raise DataError(
                DataErrorCode.MANIFEST_INVALID,
                "authoritative manifest contains no committed bars",
            )
        if args.from_text is not None:
            start = parse_utc_ms(args.from_text)
        else:
            start = store_bars[-1].timestamp - timeframe_ms(args.timeframe)
        previous_bars = store_bars
    elif args.from_text is not None:
        start = parse_utc_ms(args.from_text)
        previous_bars = ()
    else:
        selection = select_latest_staging(
            args.root,
            source="exness-mt5",
            symbol=SUPPORTED_SYMBOL,
            timeframe=args.timeframe,
        )
        if selection is None:
            raise DataError(
                DataErrorCode.INVALID_ARGUMENT,
                "no staged file found with a complete, non-empty staging file; "
                "pass --from for the first update",
            )
        # The selector already verified header, rows and footer. Read again so
        # the reconciliation uses the same validated bytes.
        previous_bars = read_staging(selection.path)
        start = previous_bars[-1].timestamp - timeframe_ms(args.timeframe)
    client = _client(args)
    fetch = collect_range(
        client,
        timeframe=args.timeframe,
        start_ms=start,
        end_ms=end,
        page_span_ms=page_span_ms,
    )
    reconciled = merge_bars(previous_bars, fetch.bars)
    if args.dry_run:
        payload = {
            "status": "dry_run" if not fetch.empty else "empty_result",
            "classification": _classify(args, client, fetch, start, end),
            "authoritative": authoritative,
            "bars": len(reconciled.bars),
            "fetched_bars": len(fetch.bars),
            "pages": fetch.pages,
            "empty_pages": fetch.empty_pages,
            "inserted": reconciled.inserted,
            "unchanged": reconciled.unchanged,
            "revisions": reconciled.revised,
            "fetch_revisions": fetch.revisions,
            "revision_details": [revision_to_dict(item) for item in reconciled.revisions],
            "staging": None,
            "staging_selection": _selection_payload(selection) if selection is not None else None,
            "store_import": None,
            "wrote": False,
        }
        _print_payload(payload, args.json)
        return 4 if fetch.empty else 0
    if fetch.empty:
        payload = {
            "status": "empty_result",
            "classification": _classify(args, client, fetch, start, end),
            "authoritative": authoritative,
            "bars": len(previous_bars),
            "fetched_bars": 0,
            "inserted": 0,
            "unchanged": 0,
            "revisions": 0,
            "staging": None,
            "staging_selection": _selection_payload(selection) if selection is not None else None,
            "store_import": None,
            "wrote": False,
        }
        _print_payload(payload, args.json)
        return 4
    if authoritative:
        stage_from = start
        stage_to = max(end, fetch.bars[-1].timestamp)
        bars_to_stage = fetch.bars
    elif selection is not None and reconciled.bars:
        # Keep the previously staged data continuous. The file range reflects
        # the actual first/last market timestamp, not just this fetch window.
        stage_from = reconciled.bars[0].timestamp
        stage_to = max(end, reconciled.bars[-1].timestamp)
        bars_to_stage = reconciled.bars
    else:
        stage_from = start
        stage_to = end
        bars_to_stage = fetch.bars
    path = _stage(args, bars_to_stage, stage_from, stage_to)
    store_import = None
    if authoritative:
        store_import = import_staging_file(
            path,
            root=args.root,
            timeframe=args.timeframe,
            source=SOURCE,
            symbol=SUPPORTED_SYMBOL,
            command="update",
        ).as_dict()
    payload = {
        "status": "ok",
        "classification": _classify(args, client, fetch, start, end),
        "authoritative": authoritative,
        "bars": len(bars_to_stage),
        "fetched_bars": len(fetch.bars),
        "pages": fetch.pages,
        "empty_pages": fetch.empty_pages,
        "inserted": reconciled.inserted,
        "unchanged": reconciled.unchanged,
        "revisions": reconciled.revised,
        "fetch_revisions": fetch.revisions,
        "revision_details": [revision_to_dict(item) for item in reconciled.revisions],
        "staging": str(path),
        "staging_selection": _selection_payload(selection) if selection is not None else None,
        "store_import": store_import,
        "wrote": True,
    }
    _print_payload(payload, args.json)
    return 0


def _store_paths(args: argparse.Namespace) -> StorePaths:
    if args.timeframe is None:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "a timeframe is required for this command"
        )
    return StorePaths(
        root=args.root,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )


def _import_store(args: argparse.Namespace) -> int:
    result = import_staging_file(
        args.staging,
        root=args.root,
        timeframe=args.timeframe,
        source=args.source,
        symbol=args.symbol,
        dry_run=args.dry_run,
    )
    _print_payload({"ok": True, "import": result.as_dict()}, args.json)
    return 0


def _status(args: argparse.Namespace) -> int:
    payload = dataset_status(_store_paths(args))
    _print_payload(payload, args.json)
    return 0


def _inspect(args: argparse.Namespace) -> int:
    if not args.root.strip() or len(args.timeframe) != 1 or args.limit < 1:
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT,
            "inspect requires a Store root, exactly one --timeframe and a positive --limit",
        )
    start = _optional_utc(args.from_text)
    end = _optional_utc(args.to_text)
    if start is not None and end is not None and start >= end:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "--from must precede --to")
    paths = StorePaths(
        root=Path(args.root), source=args.source, symbol=args.symbol, timeframe=args.timeframe[0],
    )
    try:
        dataset = load_validated_store(paths)
    except OSError as exc:
        raise DataError(DataErrorCode.STORE_IO, "could not read committed Store files") from exc
    except ValueError as exc:
        # Resolving an invalid revision path (e.g. embedded NUL) can fail before stat.
        raise DataError(DataErrorCode.FILE_INTEGRITY, "invalid committed Store data") from exc
    assert dataset is not None

    # Filter only after validating the entire snapshot. Month order and row
    # order are verified, so the indices below are the original file offsets.
    rows = []
    truncated = False
    timestamp = attrgetter("timestamp")
    for entry in dataset.manifest.months:
        bars = dataset.bars_by_month[entry.month]
        first = 0 if start is None else bisect_left(bars, start, key=timestamp)
        last = len(bars) if end is None else bisect_left(bars, end, key=timestamp)
        stop = min(last, first + args.limit - len(rows))
        for index in range(first, stop):
            # Use the same exact UTC conversion as the bounds. A valid ingest
            # time can lie outside the platform's fromtimestamp() range.
            bar = asdict(bars[index])
            for field in ("timestamp", "close_time", "ingest_time"):
                bar[field] = quality_iso_utc(bar[field])
            rows.append({
                "bar": bar,
                "locator": {
                    "path": entry.path, "row_index": index, "generation": entry.generation,
                },
            })
        if stop < last:
            truncated = True
            break
    _print_payload({
        "ok": True,
        "dataset": {"source": paths.source, "symbol": paths.symbol, "timeframe": paths.timeframe},
        "manifest_revision": dataset.manifest.manifest_revision,
        "requested_range": {
            "from": quality_iso_utc(start) if start is not None else None,
            "to": quality_iso_utc(end) if end is not None else None,
            "from_ms": start, "to_ms": end, "boundary": "[from,to)",
        },
        "limit": args.limit,
        "count": len(rows),
        "truncated": truncated,
        "rows": rows,
    }, args.json)
    return 0


def _quality_binding(args: argparse.Namespace, *, strict: bool) -> int:
    if not args.report_id:
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "--quality requires --report-id")
    if strict and (args.file is not None or args.month is not None):
        raise DataError(
            DataErrorCode.INVALID_ARGUMENT, "--quality cannot be used with --file or --month"
        )
    paths = _store_paths(args)
    calendar = load_calendar(args.calendar) if args.calendar is not None else None

    from quant_runtime.data.quality_binding import check_quality_binding

    result = check_quality_binding(paths, args.report_id, calendar=calendar)
    ok = not strict or result["quality_binding"]["state"] == "MATCH"
    _print_payload({"ok": ok, **result}, args.json)
    return 0 if ok else 6


def _resolve_verify_file(args: argparse.Namespace) -> Path:
    raw = args.file
    assert raw is not None
    if raw.is_absolute():
        return raw
    cwd_candidate = Path.cwd() / raw
    if cwd_candidate.is_file():
        return cwd_candidate
    return args.root / raw


def _cleanup(args: argparse.Namespace) -> int:
    payload = cleanup_store(
        _store_paths(args), apply=args.apply, include_corrupt=args.include_corrupt
    )
    _print_payload({"ok": not payload.get("errors"), "cleanup": payload}, args.json)
    # A partial delete is not success. The audit record still records every
    # skipped and failed path, but the exit code must tell automation to stop.
    return 6 if payload.get("errors") else 0


def _lock(args: argparse.Namespace) -> int:
    paths = _store_paths(args)
    if args.lock_command == "inspect":
        payload = inspect_lock(paths, min_age_seconds=args.min_age_seconds)
    else:
        payload = recover_lock(
            paths,
            confirm_token=args.confirm_token,
            min_age_seconds=args.min_age_seconds,
        )
    _print_payload({"ok": True, "lock": payload}, args.json)
    return 0


def _recover(args: argparse.Namespace) -> int:
    paths = _store_paths(args)
    if args.apply:
        if not args.confirm:
            raise DataError(
                DataErrorCode.INVALID_ARGUMENT,
                "recover --apply requires --confirm for the explicitly scoped dataset",
            )
        payload = recover_store(paths, apply=True)
        _print_payload({"ok": True, "recover": payload}, args.json)
        return 0
    payload = inspect_recovery(paths)
    if args.report and args.report_path is not None:
        try:
            args.report_path.parent.mkdir(parents=True, exist_ok=True)
            args.report_path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=True, default=str) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            raise DataError(
                DataErrorCode.STORE_IO, "recovery report could not be written"
            ) from exc
        payload = {**payload, "report_path": str(args.report_path)}
    _print_payload({"ok": True, "recover": {**payload, "dry_run": True, "applied": False}}, args.json)
    return 0


def _optional_utc(text: str | None) -> int | None:
    return parse_quality_utc_ms(text) if text is not None else None


def _quality_report(args: argparse.Namespace) -> int:
    # Preserve CLI spelling while routing value errors through the JSON handler.
    for name in args.cross_timeframes:
        if name not in TIMEFRAME_ORDER:
            raise DataError(DataErrorCode.INVALID_ARGUMENT, f"unsupported timeframe: {name}")
    resolve_cross_pairs(
        args.timeframe, args.cross_timeframes, not args.no_auto_cross, m1_available=False,
    )
    start = _optional_utc(args.from_text)
    end = _optional_utc(args.to_text)
    calendar = (
        load_calendar(args.calendar)
        if args.calendar is not None
        else unavailable_calendar(instrument=args.symbol)
    )
    store_paths = StorePaths(
        root=args.root,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )
    if args.persist:
        result = generate_and_persist_quality_report(
            store_paths,
            calendar,
            requested_from=start,
            requested_to=end,
            cross_timeframes=args.cross_timeframes,
            auto_cross=not args.no_auto_cross,
            rule_version=args.rule_version,
        )
        _print_payload(
            {
                "ok": True,
                "report_id": result["report_id"],
                "path": result["path"],
                "written": result["written"],
                "idempotent": result["idempotent"],
                "quality_report": result["quality_report"],
            },
            args.json,
        )
        return 0
    payload = build_quality_report(
        store_paths,
        calendar,
        requested_from=start,
        requested_to=end,
        cross_timeframes=args.cross_timeframes,
        auto_cross=not args.no_auto_cross,
        rule_version=args.rule_version,
    )
    _print_payload(payload, args.json)
    return 0


def _quality_list(args: argparse.Namespace) -> int:
    payload = list_quality_reports(
        args.root,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
        requested_from=_optional_utc(args.from_text),
        requested_to=_optional_utc(args.to_text),
        created_from=_optional_utc(args.created_from),
        created_to=_optional_utc(args.created_to),
        quality_status=args.quality_status,
        limit=args.limit,
        offset=args.offset,
    )
    _print_payload(payload, args.json)
    return 0


def _quality_show(args: argparse.Namespace) -> int:
    record = get_quality_report(
        args.root,
        args.report_id,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )
    _print_payload({"ok": True, "verified": True, "report": record}, args.json)
    return 0


def _quality_verify(args: argparse.Namespace) -> int:
    payload = verify_quality_reports(
        args.root,
        report_id=args.report_id,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )
    _print_payload(payload, args.json)
    return 0 if payload.get("ok") else 6


def _quality_compare(args: argparse.Namespace) -> int:
    payload = compare_quality_reports(
        args.root,
        args.base_id,
        args.target_id,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )
    _print_payload(payload, args.json)
    return 0


def _early_history_bound(text: str | None) -> int | None:
    """The diagnostic requires extended dates, seconds and extended offsets."""
    if text is None:
        return None
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:\d{2})",
        text.strip(),
    ):
        raise DataError(DataErrorCode.INVALID_ARGUMENT, "invalid UTC millisecond bound")
    return parse_quality_utc_ms(text)


def _quality(args: argparse.Namespace) -> int:
    if args.quality_command == "early-history":
        from quant_runtime.data.early_history import build_early_history_diagnostic

        if not args.root.strip():
            raise DataError(DataErrorCode.INVALID_ARGUMENT, "missing Store root")
        result = build_early_history_diagnostic(
            StorePaths(root=Path(args.root), source=args.source, symbol=args.symbol),
            requested_from=_early_history_bound(args.from_text),
            requested_to=_early_history_bound(args.to_text),
        )
        _print_payload(result, args.json)
        return 0
    if args.quality_command == "list":
        return _quality_list(args)
    if args.quality_command == "show":
        return _quality_show(args)
    if args.quality_command == "verify":
        return _quality_verify(args)
    if args.quality_command == "compare":
        return _quality_compare(args)
    return _quality_report(args)


def _verify(args: argparse.Namespace) -> int:
    if args.file is not None:
        payload = verify_parquet_file(
            _resolve_verify_file(args), expected_month=args.month
        )
    else:
        payload = verify_dataset(_store_paths(args))
    _print_payload(payload, args.json)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:2] in (["quality", "report"], ["quality", "list"]):
        # Keep a signed year attached to its bound so argparse does not treat
        # it as another option. The quality parser will reject it as a value.
        bounds = {"--from", "--to"}
        if argv[1] == "list":
            bounds.update(("--created-from", "--created-to"))
        for i in range(len(argv) - 1, 2, -1):
            if argv[i - 1] in bounds and re.match(r"-[0-9]", argv[i]):
                argv[i - 1:i + 1] = [f"{argv[i - 1]}={argv[i]}"]
    args = None
    early = argv[:2] == ["quality", "early-history"]
    inspect = argv[:1] == ["inspect"]
    binding_json = (
        "--json" in argv and argv[0] in ("status", "verify")
        and any(
            arg.partition("=")[0] in ("--quality", "--report-id", "--calendar")
            for arg in argv
        )
    )
    try:
        args = _parser(data_errors=early or inspect or binding_json).parse_args(argv)
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "ranges":
            return _ranges(args)
        if args.command == "backfill":
            return _backfill(args)
        if args.command == "import":
            return _import_store(args)
        if args.command == "inspect":
            return _inspect(args)
        if args.command in ("status", "verify"):
            if args.quality:
                return _quality_binding(args, strict=args.command == "verify")
            if args.report_id is not None or args.calendar is not None:
                raise DataError(
                    DataErrorCode.INVALID_ARGUMENT, "--report-id and --calendar require --quality"
                )
            return _status(args) if args.command == "status" else _verify(args)
        if args.command == "quality":
            return _quality(args)
        if args.command == "cleanup":
            return _cleanup(args)
        if args.command == "lock":
            return _lock(args)
        if args.command == "recover":
            return _recover(args)
        return _update(args)
    except DataError as error:
        if inspect and args is None:
            # argparse includes raw input in syntax errors.
            error = DataError(
                DataErrorCode.INVALID_ARGUMENT,
                "inspect requires one --timeframe and valid options. See 'quant-data inspect --help'.",
            )
        if early and error.code == DataErrorCode.INVALID_ARGUMENT:
            # argparse and timestamp parsing may include raw input in messages.
            error = DataError(
                DataErrorCode.INVALID_ARGUMENT,
                "quality early-history requires --root <dir> --all-timeframes and "
                "valid options (optional UTC --from must precede --to); see --help",
            )
        if binding_json or ((early or inspect) and "--json" in argv) or getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": error.as_dict()}, indent=2))
        else:
            print(f"quant-data: {error}", file=sys.stderr)
        return error.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
