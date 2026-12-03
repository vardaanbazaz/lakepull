import argparse
import logging
import sys

import duckdb

from lakepull import __version__, config, pipeline, probe, report, sources
from lakepull.errors import LakepullError, UsageError


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be an integer >= 1, got {text!r}")
    return value


def _pages_1_to_5(text: str) -> int:
    value = _positive_int(text)
    if value > probe.MAX_PAGES:
        raise argparse.ArgumentTypeError(f"must be at most {probe.MAX_PAGES} (be kind to the API), got {text!r}")
    return value


def cmd_init(args) -> None:
    path, data_dir, created = config.init()
    print(f"{'created' if created else 'kept existing'} config: {path}")
    print(f"data folder: {data_dir}")


def cmd_sources(args) -> None:
    for name in sorted(sources.REGISTRY):
        print(name)


def cmd_run(args) -> None:
    cfg = config.load_or_init()
    loaded = pipeline.run(args.source, cfg, args.pages)
    print(f"{args.source}: {loaded.new} new, {loaded.updated} updated rows written")
    if loaded.parquet:
        print(f"parquet: {loaded.parquet}")


def cmd_probe(args) -> int:
    cfg = config.load_or_init()
    result = probe.probe(args.url, probe.parse_headers(args.header), args.pages)
    path = report.save_markdown(cfg.data_dir, result)
    result.report_path = str(path)
    if args.json:
        print(report.to_json(result))
        print(f"report saved: {path}", file=sys.stderr)
    else:
        print(report.to_terminal(result))
        print(f"\nReport saved: {path}")
    return 1 if result.outcome in probe.COULD_NOT_PROBE else 0


def cmd_query(args) -> None:
    cfg = config.load_or_init()
    if not cfg.db_path.is_file():
        raise LakepullError(f"no database yet at {cfg.db_path}. Run `lakepull run <source>` first.")
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        rel = con.sql(args.sql)
        if rel is None:
            print("ok (no result set)")
        else:
            rel.show(max_rows=1000)
    except duckdb.Error as err:
        raise LakepullError(f"query failed: {err}") from err
    finally:
        con.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lakepull", description="Pull public API data into local DuckDB and Parquet.")
    p.add_argument("--version", action="version", version=f"lakepull {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create config file and data folder").set_defaults(func=cmd_init)
    sub.add_parser("sources", help="list available sources").set_defaults(func=cmd_sources)
    r = sub.add_parser("run", help="fetch a source into DuckDB and Parquet")
    r.add_argument("source")
    r.add_argument("--pages", type=_positive_int, help="max pages (default: config default_pages)")
    r.set_defaults(func=cmd_run)
    pr = sub.add_parser("probe", help="check what an API URL returns (no setup needed)")
    pr.add_argument("url")
    pr.add_argument("--header", action="append", default=[], metavar='"Name: value"', help="send a header, e.g. an API key (repeatable)")
    pr.add_argument("--pages", type=_pages_1_to_5, default=2, help="pages to sample, 1-5 (default 2)")
    pr.add_argument("--json", action="store_true", help="print the result as JSON")
    pr.set_defaults(func=cmd_probe)
    q = sub.add_parser("query", help="run SQL on the local DuckDB (read-only)")
    q.add_argument("sql")
    q.set_defaults(func=cmd_query)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stderr)
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except UsageError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except LakepullError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
