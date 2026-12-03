"""Command line: ``apex-mr ingest``, ``reparse``, ``import-csv``, ``renormalise``,
``seed``, ``load-fx``, ``import-clients`` and ``build-site``."""

import argparse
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
            r = ingest(session, adapter, limit=args.limit, dry_run=args.dry_run)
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
    for key, reason in r.failures:
        print(f"  - {key}: {reason}")
    unknown = getattr(adapter, "unknown_columns", None)
    if unknown:
        print(f"  note: unknown columns kept in raw data only: {', '.join(unknown)}")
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

    sed = sub.add_parser("seed", help="insert placeholder sources and the example taxonomy")
    sed.set_defaults(func=_cmd_seed)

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
