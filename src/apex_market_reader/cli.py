"""Command line: ``apex-mr import-csv``, ``renormalise``, ``seed``, ``load-fx``,
``import-clients`` and ``build-site``."""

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
