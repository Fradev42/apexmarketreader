"""Command line: ``apex-mr ingest``, ``reparse``, ``rematch``, ``watchlist``,
``import-csv``, ``renormalise``, ``seed``, ``load-fx``, ``import-clients``,
``valuations`` and ``build-site``."""

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from pathlib import Path

from apex_market_reader.db import make_engine, make_session_factory
from apex_market_reader.enums import SourceType
from apex_market_reader.importer import (
    ImportFileError,
    RowFailure,
    import_csv,
    renormalise,
)


def _print_failures(failures: list[RowFailure]) -> None:
    for failure in failures:
        where = f"row {failure.row}" if failure.row else "row ?"
        print(f"  - {where}: {failure.reason}")


def _fetch_missing_rates(session) -> None:  # type: ignore[no-untyped-def]
    """After an import: fetch the ECB rates new prices need (APEX_FX_FETCH_ON_INGEST)."""
    from apex_market_reader.config import get_settings
    from apex_market_reader.fx_frankfurter import backfill_eur

    if not get_settings().apex_fx_fetch_on_ingest:
        return
    s = backfill_eur(session)
    if s.pending:
        skipped = ", ".join(f"{n} {why}" for why, n in sorted(s.skipped.items())) or "none"
        print(
            f"  EUR prices (ECB):      {s.converted} converted, skipped: {skipped}; "
            f"{s.http_requests} HTTP requests"
        )
    for error in s.errors:
        print(f"  - fx: {error}")


def _cmd_import_csv(args: argparse.Namespace) -> int:
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            summary = import_csv(session, args.path, args.source, SourceType(args.source_type))
        except ImportFileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Import of {args.path.name} into source {args.source!r}")
        print(f"  imported:              {summary.imported}")
        print(f"  skipped as duplicate:  {summary.duplicates}")
        print(f"  failed validation:     {summary.failed}")
        _fetch_missing_rates(session)
    _print_failures(summary.failures)
    if summary.unknown_columns:
        unknown = ", ".join(summary.unknown_columns)
        print(f"  note: unknown columns kept in raw data only: {unknown}")
    return 1 if args.strict and summary.failed else 0


def _cmd_renormalise(args: argparse.Namespace) -> int:
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            summary = renormalise(session, args.source)
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"Re-normalised source {args.source!r}")
    print(f"  raw documents processed: {summary.processed}")
    print(f"  observations created:    {summary.created}")
    print(f"  observations updated:    {summary.updated}")
    print(f"  failed validation:       {summary.failed}")
    _print_failures(summary.failures)
    return 1 if args.strict and summary.failed else 0


def _make_adapter(args: argparse.Namespace):  # -> SourceAdapter
    from apex_market_reader.sources import ADAPTERS, CsvSource

    cls = ADAPTERS[args.adapter]
    if cls is CsvSource:
        return CsvSource(args.source_name or CsvSource().source_name, getattr(args, "path", None))
    if getattr(args, "path", None) is not None:
        raise ValueError(f"source {args.adapter!r} does not read a file")
    return cls(args.source_name) if args.source_name else cls()  # type: ignore[call-arg]


def _cmd_ingest(args: argparse.Namespace) -> int:
    from apex_market_reader.sources import ADAPTERS
    from apex_market_reader.sources.http import UserAgentMissing
    from apex_market_reader.sources.registry import REGISTRY, fetch_refusal
    from apex_market_reader.sources.runner import SourceRefused, ingest

    if args.adapter not in ADAPTERS:
        # A registered source without an adapter: say why, and never fetch anything.
        refusal = fetch_refusal(REGISTRY.get(args.adapter), args.adapter)
        reason = refusal or "allowed by the registry, but no adapter is built for it yet"
        print(f"error: {args.adapter}: {reason}", file=sys.stderr)
        return 2
    try:
        adapter = _make_adapter(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if adapter.name == "csv" and args.path is None:
        print("error: the csv source needs a file: apex-mr ingest csv <file>", file=sys.stderr)
        return 2
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            r = ingest(
                session,
                adapter,
                limit=args.limit,
                dry_run=args.dry_run,
                only_watchlist=args.only_watchlist,
                budget=args.max_requests,
            )
        except (SourceRefused, UserAgentMissing, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    label = " (dry run: nothing written)" if r.dry_run else f" (run {r.run_id})"
    print(f"Ingest {r.adapter} into source {r.source_name!r}{label}: {r.status.value}")
    print(f"  items discovered:      {r.items_discovered}")
    print(f"  HTTP requests:         {r.http_requests}")
    print(f"  cached (not fetched):  {r.cache_hits}")
    print(f"  raw documents stored:  {r.documents_stored}")
    print(f"  skipped as duplicate:  {r.duplicates}")
    print(f"  observations created:  {r.observations_created}")
    print(f"  observations updated:  {r.observations_updated}")
    print(f"  failed:                {r.failed}")
    print(
        f"  {f'watchlist v{r.watchlist_version}:':23}{r.records_matched} matched, "
        f"{r.records_unmatched} unmatched, {r.records_skipped} skipped (not on the watchlist)"
    )
    if r.request_budget is not None:
        planned = "-" if r.requests_planned is None else r.requests_planned
        print(
            f"  requests:              budget {r.request_budget}, planned {planned}, "
            f"spent {r.http_requests}" + (" (budget reached)" if r.budget_reached else "")
        )
    if r.plan is not None:
        print(
            f"  watchlist queries:     {len(r.plan.queries)} planned, "
            f"{len(r.plan.not_due)} not due, {len(r.plan.over_budget)} over budget"
        )
    for key, reason in r.failures:
        print(f"  - {key}: {reason}")
    unknown = getattr(adapter, "unknown_columns", None)
    if unknown:
        print(f"  note: unknown columns kept in raw data only: {', '.join(unknown)}")
    if not r.dry_run and r.observations_created + r.observations_updated:
        with make_session_factory(engine)() as session:
            _fetch_missing_rates(session)
    if r.error:
        print(f"error: {r.error}", file=sys.stderr)
        return 2
    return 1 if args.strict and r.failed else 0


def _cmd_reparse(args: argparse.Namespace) -> int:
    from apex_market_reader.sources.runner import reparse

    try:
        adapter = _make_adapter(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            summary = reparse(session, adapter)
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"Re-parsed source {adapter.source_name!r} from stored raw documents (no network)")
    print(f"  raw documents processed: {summary.processed}")
    print(f"  observations created:    {summary.created}")
    print(f"  observations updated:    {summary.updated}")
    print(f"  failed validation:       {summary.failed}")
    _print_failures(summary.failures)
    return 1 if args.strict and summary.failed else 0


def _cmd_rematch(args: argparse.Namespace) -> int:
    from apex_market_reader.watchlist import WatchlistError, get_watchlist, rematch

    try:
        watchlist = get_watchlist()
    except WatchlistError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            s = rematch(session, args.source, watchlist)
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    scope = f"source {args.source!r}" if args.source else "all sources"
    print(f"Rematched observations of {scope} against watchlist version {watchlist.version}")
    print(f"  observations:  {s.total}")
    print(f"  matched:       {s.matched}")
    print(f"  unmatched:     {s.unmatched}")
    print(f"  changed:       {s.changed}")
    for entry_id, n in sorted((s.by_entry or {}).items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"    {n:4d}  {entry_id}")
    return 0


def _cmd_watchlist_list(args: argparse.Namespace) -> int:
    from apex_market_reader.watchlist import WatchlistError, get_watchlist

    try:
        wl = get_watchlist()
    except WatchlistError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    tiers = {t: sum(e.tier == t for e in wl.entries) for t in "ABCD"}
    per_tier = ", ".join(f"{t} {n}" for t, n in tiers.items())
    print(f"Watchlist version {wl.version}: {len(wl.entries)} entries ({per_tier})")
    for e in sorted(wl.entries, key=lambda e: (e.tier, e.priority, e.id)):
        years = f"{e.year_from}-{e.year_to}"
        print(f"  {e.tier}  p{e.priority}  {e.id:38s} {e.label:44s} {years}")
    return 0


def _cmd_watchlist_match(args: argparse.Namespace) -> int:
    from apex_market_reader.watchlist import WatchlistError, explain, find_match, get_watchlist

    try:
        wl = get_watchlist()
    except WatchlistError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    found = find_match(args.make, None, None, args.year, args.title, wl)
    if found is None:
        print(f"no match: {args.title!r}" + (f" ({args.year})" if args.year else ""))
    else:
        e = found.entry
        variant = f", variant {found.variant.name}" if found.variant else ""
        print(f"match: {e.id} ({e.label}, tier {e.tier}, priority {e.priority}{variant})")
    for c in explain(args.make, None, None, args.year, args.title, wl):
        mark = "+" if c.ok else "-"
        print(f"  {mark} {c.entry.id}: {c.reason}")
    return 0 if found else 1


def _cmd_seed(args: argparse.Namespace) -> int:
    from apex_market_reader.seed import seed

    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        summary = seed(session)
    print("Seed (idempotent)")
    print(
        f"  sources:        {summary.sources_created} created, {summary.sources_existing} existing"
    )
    print(
        f"  taxonomy nodes: {summary.taxonomy_created} created, "
        f"{summary.taxonomy_existing} existing"
    )
    return 0


def _cmd_valuations(args: argparse.Namespace) -> int:
    import json

    from apex_market_reader.valuations.autouncle import AutoUncleError
    from apex_market_reader.valuations.job import parse_month, run_valuations

    try:
        month = parse_month(args.month) if args.month else None
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.explain:
        return _explain_valuations(args, month)
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            s = run_valuations(
                session,
                month=month,
                holding_id=args.vehicle_id,
                dry_run=args.dry_run,
                force=args.force,
            )
        except (AutoUncleError, LookupError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    mode = "dry run: no requests, nothing written" if s.dry_run else "run"
    print(f"AutoUncle valuations for {s.month:%Y-%m} ({mode})")
    print(f"  market:    {s.market or '(AUTOUNCLE_MARKET not set)'}")
    print(f"  contract:  {s.contract}")
    for item in s.items:
        missing = f" [missing: {', '.join(item.missing)}]" if item.missing else ""
        done = f" [{item.existing.value} this month]" if item.existing else ""
        print(f"  #{item.holding_id} {item.client_slug}: {item.label}{missing}{done}")
        if s.dry_run:
            print(f"      action:  {item.action}")
            print(f"      payload: {json.dumps(item.payload, ensure_ascii=False)}")
        elif item.outcome is not None:
            detail = f" ({item.detail})" if item.detail else ""
            print(f"      {item.outcome.value}{detail}")
        else:
            print(f"      {item.action}")
    label = "would call" if s.dry_run else "processed"
    print(f"  {label + ':':14}{s.processed}")
    if not s.dry_run:
        print(f"  ok:           {s.ok}")
        print(f"  no_valuation: {s.no_valuation}")
        print(f"  errors:       {s.errors}")
    print(f"  skipped:      {s.skipped} (missing input)")
    print(f"  routed:       {s.routed} (segment policy: AutoUncle not asked)")
    print(f"  already done: {s.already_done}")
    print(f"  API calls:    {s.api_calls}")
    return 1 if s.errors else 0


def _explain_valuations(args: argparse.Namespace, month: dt.date | None) -> int:
    """Routing decision per car: no requests, no writes, no key needed."""
    from apex_market_reader.valuations.job import month_start, select_holdings
    from apex_market_reader.valuations.routing import RoutingConfig, route

    month = month_start(month or dt.date.today())
    cfg = RoutingConfig.from_settings()
    engine = make_engine(args.database_url)
    counts: dict[str, int] = {}
    with make_session_factory(engine)() as session:
        try:
            holdings = select_holdings(session, args.vehicle_id)
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Valuation routing for {month:%Y-%m} (explain: no requests, nothing written)")
        print(
            f"  min comps {cfg.min_comps} in {cfg.comps_window_months} months;"
            f" no_valuation cooldown {cfg.cooldown_months} months"
        )
        for h in holdings:
            r = route(session, h, month, cfg)
            counts[r.action] = counts.get(r.action, 0) + 1
            seg = r.segment.value if r.segment else "unknown"
            median = f", median EUR {r.comps.median_eur}" if r.comps.median_eur else ""
            print(f"  #{h.id} {h.make} {h.model} ({h.model_year or '?'}): {seg}")
            print(f"      comps: {r.comps.count}{median}")
            print(f"      AutoUncle: {r.action} - {r.reason}")
        session.rollback()
    print("  AutoUncle calls this month: " + str(counts.get("call", 0)))
    print(f"  without routing (one call per car): {len(holdings)}")
    print("  API calls: 0")
    return 0


def _cmd_classify_vehicles(args: argparse.Namespace) -> int:
    from apex_market_reader.enums import VehicleSegment
    from apex_market_reader.models import Holding
    from apex_market_reader.valuations.segments import (
        LABELS,
        Thresholds,
        classify_all,
        set_override,
    )

    year = args.year or dt.date.today().year
    t = Thresholds.from_settings()
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        if args.vehicle_id is not None:
            holding = session.get(Holding, args.vehicle_id)
            if holding is None:
                print(f"error: no client car with id {args.vehicle_id}", file=sys.stderr)
                return 2
            try:
                if args.clear_override:
                    set_override(holding, None, None, year, t)
                elif args.override:
                    set_override(holding, VehicleSegment(args.override), args.reason, year, t)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            session.commit()
        s = classify_all(session, year, t, write=not args.dry_run)
    mode = " (dry run: nothing written)" if args.dry_run else ""
    print(
        f"Segments for {year}{mode}: oldtimer >= {t.oldtimer_min_age} years,"
        f" youngtimer >= {t.youngtimer_min_age}"
    )
    for car in s.cars:
        seg = LABELS[car.effective] if car.effective else "onbekend (geen bouwjaar)"
        override = f" [override; computed {car.computed}]" if car.override else ""
        age = "?" if car.age is None else car.age
        print(f"  #{car.holding_id:<4} age {age:>3}: {seg}{override}")
    for name, n in sorted(s.counts.items()):
        print(f"  {name + ':':18}{n}")
    print(f"  changed:          {s.changed}")
    return 0


def _cmd_fx_backfill(args: argparse.Namespace) -> int:
    from apex_market_reader.fx_frankfurter import backfill_eur

    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        s = backfill_eur(session, fetch=not args.no_fetch, all_records=args.all)
    print("EUR backfill at ECB reference rates (Frankfurter, provider ECB)")
    print(f"  prices to convert:          {s.pending}")
    print(f"  converted:                  {s.converted}")
    print(f"  skipped:                    {sum(s.skipped.values())}")
    for reason, n in sorted(s.skipped.items()):
        print(f"    {n:5d}  {reason}")
    print(f"  rate requests (ranges):     {s.range_requests}")
    print(f"  HTTP requests:              {s.http_requests}")
    print(f"  rates stored:               {s.rates_stored}")
    print(f"  distinct rate dates fetched: {len(s.rate_dates_fetched)}")
    for error in s.errors:
        print(f"  - {error}")
    return 1 if s.errors else 0


def _cmd_refresh_hicp(args: argparse.Namespace) -> int:
    from apex_market_reader.hicp import HicpError, refresh_hicp

    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            s = refresh_hicp(session)
        except HicpError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    scope = "full series" if s.since is None else f"since {s.since:%Y-%m} (revision window)"
    print(f"HICP {s.series_id}: {scope}")
    print(f"  unit:          {s.unit} (base {s.base_year}=100)" + (" REBASED" if s.rebased else ""))
    print(f"  inserted:      {s.inserted}")
    print(f"  updated:       {s.updated} (revised by Eurostat)")
    print(f"  unchanged:     {s.unchanged}")
    if s.first_period and s.latest_period:
        flag = s.latest_flag
        label = f" [{flag}: {s.flag_labels.get(flag, '?')}]" if flag else ""
        print(f"  series:        {s.first_period:%Y-%m} .. {s.latest_period:%Y-%m}{label}")
    print(f"  HTTP requests: {s.http_requests}")
    return 0


def _cmd_decode_vin(args: argparse.Namespace) -> int:
    from apex_market_reader.vin import (
        apply_field,
        compare,
        decode_holdings,
        default_decoders,
        select_for_decoding,
    )

    if (args.vehicle_id is None) == (not args.all_missing):
        print("error: give exactly one of --vehicle-id or --all-missing", file=sys.stderr)
        return 2
    if args.apply_field and args.vehicle_id is None:
        print("error: --apply-field needs --vehicle-id", file=sys.stderr)
        return 2
    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        holdings = select_for_decoding(
            session, holding_id=args.vehicle_id, all_missing=args.all_missing
        )
        if args.vehicle_id is not None and not holdings:
            print(f"error: no client car with id {args.vehicle_id}", file=sys.stderr)
            return 2
        # Cars are shown by id and VIN only, never with the client's name.
        if args.apply_field:
            holding = holdings[0]
            for name in args.apply_field:
                try:
                    found = apply_field(session, holding, name)
                except ValueError as exc:
                    print(f"error: {exc}", file=sys.stderr)
                    return 2
                print(
                    f"#{holding.id} {name}: {found.manual!r} -> {getattr(holding, name)!r}"
                    f" (from {found.provider})"
                )
            return 0
        s = decode_holdings(
            session,
            holdings,
            default_decoders(),
            providers=args.provider,
            dry_run=args.dry_run,
            force=args.force,
        )
        mode = "DRY RUN (no requests, nothing stored)" if args.dry_run else "decode"
        print(f"decode-vin: {mode}")
        by_holding: dict[int, list] = {}
        for step in s.steps:
            by_holding.setdefault(step.holding_id, []).append(step)
        for holding in holdings:
            ident = holding.identifier_normalised or "-"
            year = holding.model_year or "?"
            print(f"  #{holding.id:<4} {holding.identifier_type.value:<8} {ident:<20} ({year})")
            for step in by_holding.get(holding.id, []):
                status = f" -> {step.status.value}" if step.status else ""
                reason = f" ({step.reason})" if step.reason else ""
                print(f"        {step.provider:<8} {step.action}{status}{reason}")
            if args.vehicle_id is not None and not args.dry_run:
                for sug in compare(session, holding):
                    if sug.decoded is not None:
                        flag = (
                            f"  << {sug.state.upper()}"
                            if sug.state in ("mismatch", "conflict")
                            else ""
                        )
                        print(
                            f"        {sug.field:<11} manual {sug.manual!r:<18} decoded"
                            f" {sug.decoded!r} [{sug.provider}]{flag}"
                        )
        types = ", ".join(f"{k}: {v}" for k, v in sorted(s.by_type.items()))
        print(f"  cars: {s.holdings} ({types})")
        print(
            f"  requests to send: {s.count('call')}"
            if args.dry_run
            else f"  rows stored: {s.rows_added}"
        )
        print(f"  HTTP requests: {s.http_requests}")
    return 0


def _cmd_load_fx(args: argparse.Namespace) -> int:
    from apex_market_reader.fx import ECB_SOURCE, FxFileError, load_rates

    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            n = load_rates(session, args.path, args.source or ECB_SOURCE)
        except FxFileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"Loaded {n} exchange rates from {args.path.name} ({args.source or ECB_SOURCE})")
    return 0


def _cmd_import_clients(args: argparse.Namespace) -> int:
    from apex_market_reader.clients import ClientFileError, import_clients

    engine = make_engine(args.database_url)
    with make_session_factory(engine)() as session:
        try:
            summary = import_clients(session, args.path)
        except ClientFileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"Import of {args.path.name}")
    print(f"  clients:    {summary.clients_created} created, {summary.clients_updated} updated")
    print(f"  holdings:   {summary.holdings}")
    print(f"  valuations: {summary.valuations}")
    print(f"  advice:     {summary.advice}")
    print(f"  photos:     {summary.images}")
    return 0


def _cmd_build_site(args: argparse.Namespace) -> int:
    from apex_market_reader.site import BuildInfo, PrivateClientDataError, build_site

    engine = make_engine(args.database_url)
    info = BuildInfo.from_env(lint=args.lint, junit=args.junit)
    with make_session_factory(engine)() as session:
        try:
            index, has_fonts = build_site(
                session, args.out, info, args.node_modules, media_dir=args.media
            )
        except PrivateClientDataError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
    print(f"Wrote {index}")
    if not has_fonts:
        print("  note: web fonts not found; run `npm ci` first (falling back to system fonts)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apex-mr", description="APEX Market Reader")
    parser.add_argument(
        "--database-url", default=None, help="override DATABASE_URL for this command"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    from apex_market_reader.sources import ADAPTERS
    from apex_market_reader.sources.registry import REGISTRY

    ing = sub.add_parser("ingest", help="fetch a source, store raw documents, normalise")
    sources_help = f"one of: {', '.join(sorted(ADAPTERS))} (see docs/sources.md)"
    known = sorted(set(ADAPTERS) | set(REGISTRY))
    ing.add_argument(
        "adapter",
        choices=known,
        metavar="source",
        help=f"{sources_help}; registered sites ({', '.join(sorted(REGISTRY))}) are "
        "refused unless sources/registry.py allows them",
    )
    ing.add_argument("path", type=Path, nargs="?", help="the file, for the csv source")
    ing.add_argument("--source-name", default=None, help="sources.name to write to")
    ing.add_argument("--limit", type=int, default=None, help="at most N items")
    ing.add_argument(
        "--dry-run", action="store_true", help="do everything, then roll the database back"
    )
    ing.add_argument(
        "--only-watchlist",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="skip records that match no watchlist entry (default: APEX_ONLY_WATCHLIST, "
        "else on for paid sources only); raw documents are always kept",
    )
    ing.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="HTTP request budget for this run (default: APEX_MAX_REQUESTS_PER_RUN)",
    )
    ing.add_argument("--strict", action="store_true", help="exit 1 if any item failed")
    ing.set_defaults(func=_cmd_ingest)

    rep = sub.add_parser("reparse", help="rebuild observations from stored raw documents")
    rep.add_argument("adapter", choices=sorted(ADAPTERS), metavar="source", help=sources_help)
    rep.add_argument("--source-name", default=None, help="sources.name to re-parse")
    rep.add_argument("--strict", action="store_true", help="exit 1 if any document failed")
    rep.set_defaults(func=_cmd_reparse)

    imp = sub.add_parser("import-csv", help="import a CSV file (see docs/csv-import.md)")
    imp.add_argument("path", type=Path)
    imp.add_argument("--source", required=True, help="source name; created if new")
    imp.add_argument(
        "--source-type",
        choices=[t.value for t in SourceType],
        default=SourceType.APEX_INTERNAL.value,
        help="type for a newly created source (default: apex_internal)",
    )
    imp.add_argument("--strict", action="store_true", help="exit 1 if any row failed")
    imp.set_defaults(func=_cmd_import_csv)

    ren = sub.add_parser("renormalise", help="rebuild observations from raw documents")
    ren.add_argument("--source", required=True)
    ren.add_argument("--strict", action="store_true", help="exit 1 if any row failed")
    ren.set_defaults(func=_cmd_renormalise)

    rem = sub.add_parser("rematch", help="recompute watchlist matches of stored observations")
    rem.add_argument("--source", default=None, help="only this source (sources.name)")
    rem.set_defaults(func=_cmd_rematch)

    wat = sub.add_parser("watchlist", help="the watchlist of models (config/watchlist.yaml)")
    wsub = wat.add_subparsers(dest="watchlist_command", required=True)
    wl_list = wsub.add_parser("list", help="show every entry by tier")
    wl_list.set_defaults(func=_cmd_watchlist_list)
    wl_match = wsub.add_parser("match", help="which entry a title matches, and why (debugging)")
    wl_match.add_argument("title", help='e.g. "1995 Porsche 911 Carrera 2 (993)"')
    wl_match.add_argument("--year", type=int, default=None)
    wl_match.add_argument("--make", default=None, help="if the title does not name it")
    wl_match.set_defaults(func=_cmd_watchlist_match)

    sed = sub.add_parser("seed", help="insert placeholder sources and the example taxonomy")
    sed.set_defaults(func=_cmd_seed)

    val = sub.add_parser(
        "valuations", help="monthly AutoUncle valuations of client cars (docs/autouncle.md)"
    )
    val.add_argument(
        "--dry-run", action="store_true", help="build the payloads; no requests, no writes"
    )
    val.add_argument("--vehicle-id", type=int, default=None, help="only this car (holdings.id)")
    val.add_argument("--month", default=None, help="YYYY-MM (default: the current month)")
    val.add_argument(
        "--force", action="store_true", help="re-value even if the month has a row (replaces it)"
    )
    val.add_argument(
        "--explain",
        action="store_true",
        help="show the routing decision per car; no requests, nothing written",
    )
    val.set_defaults(func=_cmd_valuations)

    seg = sub.add_parser(
        "classify-vehicles",
        help="set the age segment of every client car (docs/valuation-routing.md)",
    )
    seg.add_argument("--dry-run", action="store_true", help="show the result; write nothing")
    seg.add_argument("--year", type=int, default=None, help="reference year (default: this year)")
    seg.add_argument("--vehicle-id", type=int, default=None, help="car to override")
    seg.add_argument(
        "--override", choices=["oldtimer", "youngtimer", "modern_exclusive"], default=None
    )
    seg.add_argument("--reason", default=None, help="why (required with --override)")
    seg.add_argument("--clear-override", action="store_true")
    seg.set_defaults(func=_cmd_classify_vehicles)

    fxb = sub.add_parser(
        "fx-backfill", help="convert prices to EUR at the ECB rate of their date (docs/fx.md)"
    )
    fxb.add_argument("--all", action="store_true", help="recompute rows that already have EUR")
    fxb.add_argument(
        "--no-fetch", action="store_true", help="use stored rates only (no HTTP requests)"
    )
    fxb.set_defaults(func=_cmd_fx_backfill)

    hicp = sub.add_parser(
        "refresh-hicp", help="fetch the Belgian HICP from Eurostat (docs/hicp.md)"
    )
    hicp.set_defaults(func=_cmd_refresh_hicp)

    vin = sub.add_parser("decode-vin", help="classify and decode client cars' VINs (docs/vin.md)")
    vin.add_argument("--vehicle-id", type=int, help="one client car (holdings.id)")
    vin.add_argument(
        "--all-missing", action="store_true", help="every car whose identifier has no decode"
    )
    vin.add_argument("--dry-run", action="store_true", help="show the plan; no requests")
    vin.add_argument(
        "--provider",
        action="append",
        choices=["offline", "vpic", "eu"],
        help="only this provider (repeatable)",
    )
    vin.add_argument("--force", action="store_true", help="ignore the cache")
    vin.add_argument(
        "--apply-field",
        action="append",
        choices=["make", "model", "model_year"],
        help="copy the decoded value onto the manual field (with --vehicle-id)",
    )
    vin.set_defaults(func=_cmd_decode_vin)

    fx = sub.add_parser("load-fx", help="load ECB reference rates (see data/fx/)")
    fx.add_argument("path", type=Path)
    fx.add_argument("--source", default=None, help="name stored with each rate")
    fx.set_defaults(func=_cmd_load_fx)

    cli = sub.add_parser("import-clients", help="load client collections from a JSON file")
    cli.add_argument("path", type=Path)
    cli.set_defaults(func=_cmd_import_clients)

    site = sub.add_parser("build-site", help="render the static site (preview deploys)")
    site.add_argument("--out", type=Path, default=Path("site"), help="output directory")
    site.add_argument(
        "--node-modules",
        type=Path,
        default=Path("node_modules"),
        help="where `npm ci` installed the Fontsource fonts",
    )
    site.add_argument(
        "--media",
        type=Path,
        default=Path("media"),
        help="folder with the holdings' photos (media/holdings/<client>/<holding>/)",
    )
    site.add_argument("--junit", type=Path, default=None, help="pytest JUnit XML report")
    site.add_argument(
        "--lint", choices=["success", "failure"], default=None, help="outcome of ruff checks"
    )
    site.set_defaults(func=_cmd_build_site)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
