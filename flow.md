# Flow

## Entry points

- Console script `lakepull` -> `lakepull/cli.py:main` (also `python -m lakepull.cli`).
- No server, routes or background jobs.

## Order of execution

1. `cli.py:main` sets up stderr logging, parses args (`cli.py:build_parser`), calls the subcommand.
2. `LakepullError` is caught in `main`: prints `error: ...`, returns 1. Other exceptions are not caught.

| Command | Handler | Does |
| --- | --- | --- |
| `init` | `cli.py:cmd_init` | `config.py:init` writes config (if absent) and creates the data folder |
| `sources` | `cli.py:cmd_sources` | prints `sources/__init__.py:REGISTRY` keys |
| `run <source> [--pages N]` | `cli.py:cmd_run` | `config.py:load_or_init` -> `pipeline.py:run` |
| `query "<SQL>"` | `cli.py:cmd_query` | `config.py:load_or_init` -> read-only DuckDB connect -> `rel.show()` |
| `probe <url> [--header H]... [--pages 1-5] [--json]` | `cli.py:cmd_probe` | see "Call graph for `probe`" |

`config.py:load_or_init` writes the default config (via `config.py:init`) when none exists, then loads it and creates the data folder. `main` returns the handler's return value as the exit code (`cmd_probe` returns 1 when the API did not work).

## Call graph for `run`

```mermaid
flowchart TD
    main[cli.py:main] --> cmd_run[cli.py:cmd_run]
    cmd_run --> load_config[config.py:load_config]
    cmd_run --> run[pipeline.py:run]
    run --> get[sources/__init__.py:get]
    run --> make_session[http.py:make_session]
    run --> fetch[sources/breweries.py:fetch]
    fetch --> get_json[http.py:get_json]
    run --> transform[transform.py:transform]
    transform --> coerce[schema.py:coerce]
    run --> upsert[load.py:upsert]
    upsert --> build_ddl[schema.py:build_ddl]
    upsert --> ident[schema.py:ident]
    upsert --> parquet_path[load.py:parquet_path]
```

Inside `load.py:upsert`: create table if missing -> temp `_stage` table -> insert rows -> count ids already present (updated) -> BEGIN -> `INSERT ... ON CONFLICT DO UPDATE` -> `COPY _stage TO` Parquet -> COMMIT (ROLLBACK and delete the file on error).

## Call graph for `probe`

```mermaid
flowchart TD
    cmd_probe[cli.py:cmd_probe] --> load_or_init[config.py:load_or_init]
    cmd_probe --> parse_headers[probe.py:parse_headers]
    cmd_probe --> probe[probe.py:probe]
    probe --> client[probe.py:_Client.get]
    client --> make_session[http.py:make_session]
    probe --> analyze_[probe.py:_analyze]
    analyze_ --> find_records[analyze.py:find_records]
    analyze_ --> explore[probe.py:_explore]
    explore --> find_hints[paginate.py:find_hints]
    explore --> next_url[paginate.py:next_url]
    explore --> differs[paginate.py:differs]
    analyze_ --> analyze_fields[analyze.py:analyze_fields]
    probe --> build[snippets.py:build]
    probe --> verdict[probe.py:_verdict]
    probe --> mask[redact.py:mask_url / mask_headers]
    cmd_probe --> save[report.py:save_markdown]
    cmd_probe --> render[report.py:to_terminal / to_json]
    save --> to_markdown[report.py:to_markdown]
    render --> content[report.py:_content]
    to_markdown --> content
    content --> used_in[terms.py:used_in]
```

Order inside `probe.py:probe`: validate URL and `--pages` -> `_Client` (budget = pages + 1) -> first request -> `_fill_response` (status, auth, rate limit, CORS) -> pick an outcome by status/body (`_fail` builds the plain-language problem) -> if JSON worked: `_analyze` finds the records, `_explore` tries to fetch page 2 (and on), fields are measured over the sampled records -> snippets -> verdict. Network failures and HTTP errors become a `ProbeResult` with `ok=False`; only bad input (URL, header, pages) raises `LakepullError`.

`report.py:_details` builds the (label, text) facts once; `to_terminal` and `to_markdown` only format them.

## Files

- `schema.py`: `Column`, identifier quoting, DDL/INSERT/UPDATE column lists, value coercion.
- `sources/<name>.py`: `NAME`, `TABLE`, `COLUMNS`, `fetch`.
- `errors.py`: `LakepullError`.
- `probe.py`: `ProbeResult`, the request budget client, outcomes and verdict.
- `analyze.py`: find the records array, measure fields. `paginate.py`: pagination hints and next-page addresses.
- `snippets.py`: curl / Python / JavaScript code. `redact.py`: secret masking.
- `report.py`: terminal, Markdown and JSON renderers, report saving. `terms.py` + `terms.json`: term explanations.
