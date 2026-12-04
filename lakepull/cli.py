import argparse
import getpass
import logging
import os
import re
import sys
from pathlib import Path

from lakepull import __version__, apis, config, engine, keys, probe, report, schema
from lakepull.errors import LakepullError, UsageError
from lakepull.redact import looks_secret_value
from lakepull.text import plural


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
    if api.match:
        names = ", ".join(api.match)
        return (f"{names} (the --match fields). Two records are the same record when ALL of these have the same values: "
                "then the newer one updates the row. A record that differs in any of them becomes a new row, and a record with one of them empty is skipped")
    if api.primary_key:
        return f"{api.primary_key} (a record with the same {api.primary_key} updates its row)"
    return "none found. Records are matched by their full content, so a changed record becomes a new row (the old row stays)"


# ---------- keys ----------

ASK = "This API needs a key. Paste it (it will be hidden), or press Enter to skip."


def _is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _ask_hidden(prompt: str) -> str:
    try:
        return getpass.getpass(prompt + "\n> ").strip()
    except EOFError:
        return ""


def _key_from_env(var: str | None) -> str | None:
    """The key held in the environment variable named by --key-env (the name, never the key itself, is on the command line)."""
    if not var:
        return None
    shown = "***" if looks_secret_value(var) else var
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", var):
        raise UsageError(f"--key-env takes the NAME of an environment variable (for example MY_KEY), not the key itself. Got {shown!r}.")
    value = os.environ.get(var, "").strip()
    if not value:
        raise UsageError(f"--key-env {shown}: that environment variable is not set (or is empty). It must hold the key; set it first, for example `export {shown}=...`.")
    return keys.clean_value(value)


def _no_terminal_help(command: str) -> str:
    return (
        "This API needs a key, and lakepull cannot ask for it here (there is no terminal to type in). "
        f"Put the key in an environment variable, then name the variable: `export MY_KEY=...` and `{command} --key-env MY_KEY`."
    )


def _get_key(stored_name: str | None, host: str, supplied: str | None, command: str) -> str | None:
    """A key for an API that refused us: given with --key-env, already stored (for this API or its host), or typed (hidden). None when skipped."""
    if supplied:
        return supplied
    if stored_name and (found := keys.get(stored_name, host)):
        print(found.reuse_note or f"Using the key stored for {stored_name!r} ({found.source}).")
        return found.value
    if not _is_interactive():
        raise LakepullError(_no_terminal_help(command))
    return keys.clean_value(value) if (value := _ask_hidden(ASK)) else None


def _find_place(value: str, url: str, headers) -> keys.Placement:
    """Search the usual places; say which one worked."""
    found = keys.locate(value, url, headers)
    print(f"Found where the key goes: {found.placement.words} (attempt {found.attempts} of {keys.MAX_ATTEMPTS}).")
    return found.placement


def _print_stored(name: str, st: keys.Stored) -> None:
    if st.where == "keychain":
        print(f"  key:          stored in your system keychain: {st.backend.name}")
        return
    print(f"  key:          NOT stored anywhere. No system keychain works on this machine: {st.reason}.")
    print(f"                lakepull never writes a key to a plain file. To use this API, set the environment variable {st.env} in your shell")
    print(f"                (`export {st.env}=your-key`, or add that line to your shell's startup file). `lakepull run {name}` reads it.")


def cmd_save(args) -> None:
    cfg = config.load_or_init()
    headers = probe.parse_headers(args.header)
    env = keys.env_var(args.name)
    supplied = _key_from_env(args.key_env)
    place = keys.parse_key_in(args.key_in) if args.key_in else None
    key = keys.Key(place, supplied, env) if supplied and place else None
    match = [m.strip() for m in args.match.split(",") if m.strip()] if args.match else []
    if args.match is not None and not match:
        raise UsageError("--match needs the names of the fields that identify a record, separated by commas, for example --match station,pollutant_id,last_update.")
    save = lambda k: engine.save_api(cfg, args.name, args.url, headers, args.pages, replace=args.replace, key=k, match=match, dates=args.dates or "")  # noqa: E731
    try:
        res = save(key)
    except engine.NotSaved as err:
        if err.probe.outcome != "auth" or key:
            raise
        command = f"lakepull save {args.name} {args.url}"
        value = _get_key(args.name, keys.host_of(args.url), supplied, command)
        if not value:
            raise LakepullError(f"Nothing saved for API {args.name!r}: it needs a key and none was given. Run the command again with the key, or get one from the API's documentation.") from None
        key = keys.Key(place or _find_place(value, args.url, headers), value, env)
        res = save(key)
    else:
        if supplied and not key:
            print("Note: the API answered without a key, so the key was not used or stored.")
    api = res.api
    print(f"Verdict: {res.probe.verdict}\n")
    print(f"{'Replaced settings of' if args.replace else 'Saved'} API {api.name!r} to {res.path}")
    print(f"  url:          {api.url}")
    print(f"  records at:   {'.'.join(api.records_path) or '(top level of the answer)'}")
    print(f"  paging:       {_paging(api.pagination)}")
    print(f"  fields:       {len(api.fields)} ({', '.join(f['name'] for f in api.fields[:8])}{', ...' if len(api.fields) > 8 else ''})")
    print(f"  primary key:  {_key_text(api)}")
    print(f"  headers:      {', '.join(api.headers) or '(none)'}")
    if res.stored:
        print(f"  key goes in:  {api.key_placement.words}")
        _print_stored(api.name, res.stored)
    print(f"  report:       {res.report_path}")
    if res.removed_secrets and not res.stored:
        print(f"  not saved:    {', '.join(res.removed_secrets)} (secrets are never written to the settings file; add the key with `lakepull key set {api.name}`)")
    for note in res.notes:
        print(f"\nNote: {note}")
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
    print(f"auth:         key needed: {api.auth.get('needed', 'no')}; secret names: {', '.join(api.secret_names) or '(none)'}")
    if place := api.key_placement:
        print(f"key:          goes in {place.words}; {'found in the ' + res.key_source if res.key_source else 'not stored on this machine: run `lakepull key set ' + api.name + '`'}")
    elif api.secret_names:
        print(f"key:          needed, place not known yet: run `lakepull key set {api.name}`")
    if api.dates:
        what = "day first: 04-12-2026 is 4 December 2026" if api.dates == "day-first" else "month first: 04-12-2026 is 12 April 2026"
        print(f"dates:        {api.dates} ({what}). Date-like text becomes a TIMESTAMP in that order, even when it is ambiguous")
    else:
        print("dates:        order not set. Date-like text (DD-MM-YYYY) becomes a TIMESTAMP only when the order is certain (a day above 12); set it with `save --replace --dates day-first|month-first`")
    print(f"fields:       {len(api.fields)} ({'types are the real column types of the table' if res.types else 'types as guessed when saved; the table does not exist yet'})")
    for f in api.fields:
        print(f"  {f['name']}  {res.types.get(f['name'], f['type'])}")
    print(f"latest report: {res.report_path or '(none)'}")


def cmd_run(args) -> None:
    cfg = config.load_or_init()
    if args.all:
        _warn("--all fetches every page the API offers until it runs out. That can be many requests and a lot of data, and may hit the API's rate limit. Press Ctrl-C to stop.")
    res = engine.run_api(cfg, args.name, args.pages, all_pages=args.all)
    for note in res.notes:
        print(note)
    if res.fetched:
        print(f"{res.name}: fetched {plural(res.fetched, 'record')} from {plural(res.pages, 'page')}: {res.new} new, {res.updated} updated; {plural(res.new + res.updated, 'row')} written")
        print(f"matched on: {res.key}{' (a hash of the whole record)' if res.key_is_hash else ''}")
        print(f"parquet: {res.parquet}")
    if res.added_columns:
        print(f"New fields found, columns added to table {res.name!r}: {', '.join(res.added_columns)}")
    many = len(res.keys) > 1
    if res.dropped_no_key:
        what = f"an empty value in at least one match field ({res.key})" if many else f"no value for {res.key!r}"
        _warn(f"{res.name}: {plural(res.dropped_no_key, 'record')} had {what} and {'was' if res.dropped_no_key == 1 else 'were'} skipped.")
    if res.not_objects:
        _warn(f"{res.name}: {plural(res.not_objects, 'item')} {'was' if res.not_objects == 1 else 'were'} not objects and were skipped.")
    if res.duplicates:
        _warn(f"{res.name}: {plural(res.duplicates, 'record')} repeated {'a match (' + res.key + ')' if many else 'a ' + repr(res.key)} already in this batch; the last one was kept.")
    for col, value in res.made_double.items():
        print(f"column {col} changed from whole numbers to decimal numbers (DOUBLE) because of value {value}; existing values kept")
    for col, (old, value) in res.widened.items():
        print(f"column {col} changed to text because of value {value} (it was {old}; existing values kept as text)")
    if res.new_fields:
        print(f"Saved field list of {res.name!r} updated, new {'field' if len(res.new_fields) == 1 else 'fields'}: {', '.join(res.new_fields)}")


def cmd_data(args) -> None:
    cfg = config.load_or_init()
    out = engine.get_rows(cfg, args.name, args.limit, args.all_columns)
    print(format_table(out.columns, out.rows))
    print(f"\n{args.name}: showing {len(out.rows)} of {plural(out.total, 'row')}")
    if out.hidden:
        print(f"(hidden column: {', '.join(out.hidden)}. It is lakepull's own fingerprint of each record. Add --all-columns to show it.)")


def cmd_export(args) -> None:
    cfg = config.load_or_init()
    res = engine.export_api(cfg, args.name, args.format, Path(args.path).expanduser() if args.path else None)
    print(f"{res.name}: exported {plural(res.rows, 'row')} as {res.format} to {res.path}")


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
            parts.append(f"table {args.name!r} ({plural(fp.table_rows, 'row')})")
        if fp.parquet_dir:
            parts.append(f"{plural(fp.parquet_files, 'Parquet file')} in {fp.parquet_dir}")
        if fp.report_dir:
            parts.append(f"saved reports in {fp.report_dir}")
        delete = _confirm(f"Also delete the data of {args.name!r}: {'; '.join(parts)}? Exported files are never deleted.")
    host = engine.api_host(args.name)
    engine.remove_api(cfg, args.name, delete)
    deleted, others = engine.release_key(args.name, host)
    if deleted:
        print(f"deleted the key stored for {host} in your system keychain")
    elif others:
        print(f"kept the key stored for {host}: {', '.join(others)} still {'uses' if len(others) == 1 else 'use'} it")
    print(f"removed settings of API {args.name!r}" if fp.settings else f"API {args.name!r} had no settings file")
    print("deleted its table, Parquet files and reports" if delete else "kept its data (nothing else was deleted)")


def cmd_probe(args) -> int:
    cfg = config.load_or_init()
    headers = probe.parse_headers(args.header)
    supplied = _key_from_env(args.key_env)
    place = keys.parse_key_in(args.key_in) if args.key_in else None
    env = args.key_env or "LAKEPULL_KEY"
    key = keys.Key(place, supplied, env) if supplied and place else None
    result = probe.probe(args.url, headers, args.pages, key=key)
    if result.outcome == "auth" and not key:
        value = supplied
        if not value and _is_interactive():
            value = keys.clean_value(v) if (v := _ask_hidden(ASK)) else None
        if value:
            result = probe.probe(args.url, headers, args.pages, key=keys.Key(place or _find_place(value, args.url, headers), value, env))
    elif supplied and not key and result.ok:
        print("Note: the API answered without a key, so the key was not used.", file=sys.stderr)
    path = report.save_markdown(cfg.data_dir, result)
    result.report_path = str(path)
    if args.json:
        print(report.to_json(result))
        print(f"report saved: {path}", file=sys.stderr)
    else:
        print(report.to_terminal(result))
        print(f"\nReport saved: {path}")
    if result.outcome == "auth" and not supplied and not _is_interactive():
        print("\n" + _no_terminal_help(f"lakepull probe {args.url}"), file=sys.stderr)
    return 1 if result.outcome in probe.COULD_NOT_PROBE else 0


def cmd_key_set(args) -> None:
    api_name, host = engine.key_target(args.name)
    label = args.name if api_name else host
    value = _key_from_env(args.key_env)
    if not value:
        if not _is_interactive():
            raise LakepullError(f"cannot ask for the key here (there is no terminal to type in). Put it in an environment variable and run `lakepull key set {args.name} --key-env MY_KEY`.")
        value = _ask_hidden(f"Paste the key for {label!r} (it will be hidden), or press Enter to cancel.")
        if not value:
            raise LakepullError("no key entered; nothing was changed.")
    res = engine.set_key(args.name, value, args.key_in)
    if res.located:
        print(f"Found where the key goes: {res.placement.words} (attempt {res.located.attempts} of {keys.MAX_ATTEMPTS}).")
    elif res.placement:
        print(f"The key goes in the {res.placement.words}.")
    if res.stored.where == "keychain":
        print(f"Key for {res.host} stored in your system keychain: {res.stored.backend.name}")
    else:
        print(f"No system keychain works on this machine: {res.stored.reason}.")
        print(f"The key was NOT stored (lakepull never writes a key to a plain file). Set the environment variable {res.stored.env} in your shell instead:")
        print(f"  export {res.stored.env}=your-key     (add the line to your shell's startup file to keep it)")
    if res.shared_with:
        print(f"Every saved API on {res.host} uses this key: {', '.join(res.shared_with)}.")
    if res.without_place:
        print(f"These do not know where their key goes yet; run `lakepull key set <name>` for each: {', '.join(res.without_place)}.")


def cmd_key_test(args) -> int:
    res = engine.check_key(args.name)
    if res.note:
        print(res.note)
    print(f"{args.name}: {res.message} (key from the {res.source})")
    return 0 if res.ok else 1


def cmd_key_remove(args) -> None:
    api_name, host = engine.key_target(args.name)
    removed = keys.remove(host)
    if api_name:
        removed = keys.remove(api_name) or removed  # an older per-API entry
    users = [a.name for a in engine.apis_on_host(host)]
    if removed:
        print(f"Removed the key of {host} from your system keychain." + (f" {', '.join(users)} no longer {'has' if len(users) == 1 else 'have'} a key." if users else ""))
    else:
        print(f"No key of {host} was in the system keychain.")
    if (found := keys.get(api_name or "", host)) and found.source.startswith("environment"):
        print(f"The {found.source} is still set in your shell; unset it to stop using that key.")


def cmd_query(args) -> None:
    cfg = config.load_or_init()
    res = engine.run_query(cfg, args.sql)
    print(f"Tables used: {', '.join(res.tables) or '(none)'}\n")
    if not res.columns:
        print("ok (no result set)")
        return
    print(format_table(res.columns, res.rows))
    print(f"\n({plural(len(res.rows), 'row')}{', more not shown: add a LIMIT' if res.truncated else ''})")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lakepull", description="Pull public API data into local DuckDB and Parquet.")
    p.add_argument("--version", action="version", version=f"lakepull {__version__}")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("init", help="create config file and data folder").set_defaults(func=cmd_init)

    pr = sub.add_parser("probe", help="check what an API URL returns (no setup needed)")
    pr.add_argument("url")
    pr.add_argument("--header", action="append", default=[], metavar='"Name: value"', help="send a header, e.g. an API key (repeatable)")
    pr.add_argument("--pages", type=_pages_1_to_5, default=2, help="pages to sample, 1-5 (default 2)")
    pr.add_argument("--json", action="store_true", help="print the result as JSON")
    pr.add_argument("--key-env", metavar="VAR", help="read the API key from this environment variable (give its NAME, not the key)")
    pr.add_argument("--key-in", metavar="header:Name|query:name", help="where the key goes; skips the search")
    pr.set_defaults(func=cmd_probe)

    sv = sub.add_parser("save", help="probe an API and save it under a name")
    sv.add_argument("name", help=f"{apis.NAME_RULE}")
    sv.add_argument("url")
    sv.add_argument("--header", action="append", default=[], metavar='"Name: value"', help="send a header while probing; secrets are never saved")
    sv.add_argument("--pages", type=_pages_1_to_5, default=2, help="pages to sample, 1-5 (default 2)")
    sv.add_argument("--dates", choices=schema.DATE_ORDERS, help="how DD-MM-YYYY style dates are read; set, they become TIMESTAMP even when 04-12-2026 could be either order")
    sv.add_argument("--match", metavar="field1,field2,...", help="the fields that together identify a record (a composite key, used instead of record_hash)")
    sv.add_argument("--replace", action="store_true", help="probe again and overwrite the saved settings (the table is kept)")
    sv.add_argument("--key-env", metavar="VAR", help="read the API key from this environment variable (give its NAME, not the key)")
    sv.add_argument("--key-in", metavar="header:Name|query:name", help="where the key goes; skips the search")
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
    d.add_argument("--all-columns", action="store_true", help="also show record_hash, lakepull's own column")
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

    k = sub.add_parser("key", help="set, test or remove the key kept for a saved API's host (name an API or a host such as api.data.gov.in)")
    ks = k.add_subparsers(dest="key_command", required=True)
    ke = ks.add_parser("set", help="store the key in the system keychain (asks, hidden)")
    ke.add_argument("name", help="saved API name or host")
    ke.add_argument("--key-env", metavar="VAR", help="read the API key from this environment variable (give its NAME, not the key)")
    ke.add_argument("--key-in", metavar="header:Name|query:name", help="where the key goes; skips the search")
    ke.set_defaults(func=cmd_key_set)
    kt = ks.add_parser("test", help="send one request with the stored key and say if it works")
    kt.add_argument("name", help="saved API name or host")
    kt.set_defaults(func=cmd_key_test)
    kr = ks.add_parser("remove", help="delete the stored key")
    kr.add_argument("name", help="saved API name or host")
    kr.set_defaults(func=cmd_key_remove)

    rm = sub.add_parser("remove", help="delete a saved API; asks before deleting its data")
    rm.add_argument("name")
    rm.set_defaults(func=cmd_remove)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stderr)
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra:  # Python 3.11 argparse matches `export` 's optional path before a later --csv, leaving the path here
        if args.command == "export" and args.path is None and len(extra) == 1:
            args.path = extra[0]
        else:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
    try:
        if args.command is None:  # plain `lakepull`: the screen on a terminal, the help text anywhere else
            if not (sys.stdout.isatty() and sys.stdin.isatty()):
                parser.print_help()
                return 0
            from lakepull.tui.app import LakepullApp  # imported here: other commands do not pay for Textual

            LakepullApp(config.load_or_init()).run()
            return 0
        return args.func(args) or 0
    except UsageError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except LakepullError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
