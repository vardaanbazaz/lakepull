import argparse
import logging
import sys
from pathlib import Path

from lakepull import __version__, apis, config, engine, probe, report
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


def _cell(value) -> str:
    text = "NULL" if value is None else str(value).replace("\n", " ")
    return text if len(text) <= 40 else text[:39] + "…"


def format_table(columns: list[str], rows: list[tuple]) -> str:
    cells = [[_cell(v) for v in row] for row in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    line = lambda parts: "  ".join(p.ljust(w) for p, w in zip(parts, widths)).rstrip()  # noqa: E731
    return "\n".join([line(columns), line(["-" * w for w in widths]), *(line(r) for r in cells)])


def _warn(text: str) -> None:
    print(f"warning: {text}", file=sys.stderr)


def _paging(p: dict) -> str:
    names = {"page": "page numbers", "offset": "an offset", "cursor": "a cursor", "link_header": "a Link header", "none": "none found"}
    text = names.get(p.get("style"), str(p.get("style")))
    if p.get("param"):
        text += f" (?{p['param']})"
    return text if p.get("style") == "none" else f"{text}, {p.get('confidence', 'guessed')}"


def _key_text(api) -> str:
    if api.primary_key:
        return f"{api.primary_key} (a record with the same {api.primary_key} updates its row)"
    return "none found. Records are matched by their full content, so a changed record becomes a new row (the old row stays)"


def cmd_save(args) -> None:
    cfg = config.load_or_init()
    res = engine.save_api(cfg, args.name, args.url, probe.parse_headers(args.header), args.pages, replace=args.replace)
    api = res.api
    print(f"Verdict: {res.probe.verdict}\n")
    print(f"{'Replaced settings of' if args.replace else 'Saved'} API {api.name!r} to {res.path}")
    print(f"  url:          {api.url}")
    print(f"  records at:   {'.'.join(api.records_path) or '(top level of the answer)'}")
    print(f"  paging:       {_paging(api.pagination)}")
    print(f"  fields:       {len(api.fields)} ({', '.join(f['name'] for f in api.fields[:8])}{', ...' if len(api.fields) > 8 else ''})")
    print(f"  primary key:  {_key_text(api)}")
    print(f"  headers:      {', '.join(api.headers) or '(none)'}")
    print(f"  report:       {res.report_path}")
    if res.removed_secrets:
        print(f"  not saved:    {', '.join(res.removed_secrets)} (secrets are never written to the settings file; key support comes in Phase 3b)")
    print(f"\nNext: lakepull run {api.name}")


def cmd_list(args) -> None:
    cfg = config.load_or_init()
    summaries = engine.list_apis(cfg)
    if summaries:
        fmt = lambda s: s.last_run.astimezone().strftime("%Y-%m-%d %H:%M") if s.last_run else "never run"  # noqa: E731
        print(format_table(["name", "url", "last run", "rows"], [(s.name, s.url, fmt(s), "" if s.rows is None else s.rows) for s in summaries]))
    else:
        print("No APIs saved yet. Save one with `lakepull save <name> <url>`.")
    if left := engine.unsaved_builtins():
        print(f"\nBuilt-in example, saved on first use: {', '.join(left)} (try `lakepull run {left[0]} --pages 2`)")


def cmd_show(args) -> None:
    cfg = config.load_or_init()
    res = engine.show_api(cfg, args.name)
    for note in res.notes:
        print(note)
    api = res.api
    print(f"name:         {api.name}")
    print(f"file:         {res.path}")
    print(f"url:          {api.url}")
    print(f"saved at:     {api.saved_at}")
    print(f"records at:   {'.'.join(api.records_path) or '(top level of the answer)'}")
    print(f"paging:       {_paging(api.pagination)}")
    print(f"primary key:  {_key_text(api)}")
    print(f"headers:      {', '.join(f'{k}: {v}' for k, v in api.headers.items()) or '(none)'}")
    print(f"auth:         key needed: {api.auth.get('needed', 'no')}; secret names: {', '.join(api.secret_names) or '(none)'}; {api.auth.get('status', '')}")
    print(f"fields:       {len(api.fields)}")
    for f in api.fields:
        print(f"  {f['name']}  {f['type']}")
    print(f"latest report: {res.report_path or '(none)'}")


def cmd_run(args) -> None:
    cfg = config.load_or_init()
    if args.all:
        _warn("--all fetches every page the API offers until it runs out. That can be many requests and a lot of data, and may hit the API's rate limit. Press Ctrl-C to stop.")
    res = engine.run_api(cfg, args.name, args.pages, all_pages=args.all)
    for note in res.notes:
        print(note)
    if res.fetched:
        print(f"{res.name}: fetched {res.fetched} records from {res.pages} page(s): {res.new} new, {res.updated} updated rows written")
        print(f"matched on: {res.key}{' (a hash of the whole record)' if res.key_is_hash else ''}")
        print(f"parquet: {res.parquet}")
    if res.added_columns:
        print(f"New fields found, columns added to table {res.name!r}: {', '.join(res.added_columns)}")
    if res.dropped_no_key:
        _warn(f"{res.name}: {res.dropped_no_key} record(s) had no value for {res.key!r} and were skipped.")
    if res.not_objects:
        _warn(f"{res.name}: {res.not_objects} item(s) were not objects and were skipped.")
    if res.duplicates:
        _warn(f"{res.name}: {res.duplicates} record(s) repeated a {res.key!r} already in this batch; the last one was kept.")
    for col, (old, value) in res.widened.items():
        print(f"column {col} changed to text because of value {value} (it was {old}; existing values kept as text)")
    if res.new_fields:
        print(f"Saved field list of {res.name!r} updated, new field(s): {', '.join(res.new_fields)}")


def cmd_data(args) -> None:
    cfg = config.load_or_init()
    out = engine.get_rows(cfg, args.name, args.limit)
    print(format_table(out.columns, out.rows))
    print(f"\n{args.name}: showing {len(out.rows)} of {out.total} rows")


def cmd_export(args) -> None:
    cfg = config.load_or_init()
    res = engine.export_api(cfg, args.name, args.format, Path(args.path).expanduser() if args.path else None)
    print(f"{res.name}: exported {res.rows} rows as {res.format} to {res.path}")


def _confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        print("\n(no answer, so nothing was deleted)")
        return False


def cmd_remove(args) -> None:
    cfg = config.load_or_init()
    fp = engine.footprint(cfg, args.name)
    delete = False
    if fp.table_rows is not None or fp.parquet_dir or fp.report_dir:
        parts = []
        if fp.table_rows is not None:
            parts.append(f"table {args.name!r} ({fp.table_rows} rows)")
        if fp.parquet_dir:
            parts.append(f"{fp.parquet_files} Parquet file(s) in {fp.parquet_dir}")
        if fp.report_dir:
            parts.append(f"saved reports in {fp.report_dir}")
        delete = _confirm(f"Also delete the data of {args.name!r}: {'; '.join(parts)}? Exported files are never deleted.")
    engine.remove_api(cfg, args.name, delete)
    print(f"removed settings of API {args.name!r}" if fp.settings else f"API {args.name!r} had no settings file")
    print("deleted its table, Parquet files and reports" if delete else "kept its data (nothing else was deleted)")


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
    res = engine.run_query(cfg, args.sql)
    print(f"Tables used: {', '.join(res.tables) or '(none)'}\n")
    if not res.columns:
        print("ok (no result set)")
        return
    print(format_table(res.columns, res.rows))
    print(f"\n({len(res.rows)} row{'' if len(res.rows) == 1 else 's'}{', more not shown: add a LIMIT' if res.truncated else ''})")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lakepull", description="Pull public API data into local DuckDB and Parquet.")
    p.add_argument("--version", action="version", version=f"lakepull {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create config file and data folder").set_defaults(func=cmd_init)

    pr = sub.add_parser("probe", help="check what an API URL returns (no setup needed)")
    pr.add_argument("url")
    pr.add_argument("--header", action="append", default=[], metavar='"Name: value"', help="send a header, e.g. an API key (repeatable)")
    pr.add_argument("--pages", type=_pages_1_to_5, default=2, help="pages to sample, 1-5 (default 2)")
    pr.add_argument("--json", action="store_true", help="print the result as JSON")
    pr.set_defaults(func=cmd_probe)

    sv = sub.add_parser("save", help="probe an API and save it under a name")
    sv.add_argument("name", help=f"{apis.NAME_RULE}")
    sv.add_argument("url")
    sv.add_argument("--header", action="append", default=[], metavar='"Name: value"', help="send a header while probing; secrets are never saved")
    sv.add_argument("--pages", type=_pages_1_to_5, default=2, help="pages to sample, 1-5 (default 2)")
    sv.add_argument("--replace", action="store_true", help="probe again and overwrite the saved settings (the table is kept)")
    sv.set_defaults(func=cmd_save)

    sub.add_parser("list", help="saved APIs with last run and row count").set_defaults(func=cmd_list)
    sh = sub.add_parser("show", help="the saved settings of an API and its latest report")
    sh.add_argument("name")
    sh.set_defaults(func=cmd_show)

    r = sub.add_parser("run", help="pull a saved API into its DuckDB table and a Parquet snapshot")
    r.add_argument("name")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--pages", type=_positive_int, help="max pages (default 5, set by default_pages in the config)")
    g.add_argument("--all", action="store_true", help="fetch every page until the API runs out (many requests: use with care)")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("data", help="show the first rows of an API's table")
    d.add_argument("name")
    d.add_argument("--limit", type=_positive_int, default=10, help="rows to show (default 10)")
    d.set_defaults(func=cmd_data)

    q = sub.add_parser("query", help="run SQL on the local DuckDB (read-only)")
    q.add_argument("sql")
    q.set_defaults(func=cmd_query)

    e = sub.add_parser("export", help="write an API's table to a file")
    e.add_argument("name")
    fmt = e.add_mutually_exclusive_group(required=True)
    for f in engine.EXPORT_FORMATS:
        fmt.add_argument(f"--{f}", dest="format", action="store_const", const=f)
    e.add_argument("path", nargs="?", help="file or folder (default: <data folder>/exports/<name>.<format>)")
    e.set_defaults(func=cmd_export)

    rm = sub.add_parser("remove", help="delete a saved API; asks before deleting its data")
    rm.add_argument("name")
    rm.set_defaults(func=cmd_remove)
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
