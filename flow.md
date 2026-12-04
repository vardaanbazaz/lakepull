# Flow

## Entry points

- Console script `lakepull` -> `lakepull/cli.py:main` (also `python -m lakepull.cli`).
- No server, routes or background jobs.

## Order of execution

1. `cli.py:main` sets up stderr logging, parses args (`cli.py:build_parser`), calls the subcommand.
2. `LakepullError` is caught in `main`: prints `error: ...`, returns 1. Other exceptions are not caught.

| Command | Handler | Does (engine function) |
| --- | --- | --- |
| `init` | `cli.py:cmd_init` | `config.py:init` writes config (if absent) and creates the data folder |
| `probe <url> [--header H]... [--pages 1-5] [--json] [--key-env VAR] [--key-in P]` | `cli.py:cmd_probe` | see "Call graph for `probe`" |
| `save <name> <url> [--header H]... [--pages] [--replace] [--match F1,F2] [--dates day-first\|month-first] [--key-env VAR] [--key-in P]` | `cli.py:cmd_save` | `engine.py:save_api`; key flow below |
| `list` | `cli.py:cmd_list` | `engine.py:list_apis`, `engine.py:unsaved_builtins` |
| `show <name>` | `cli.py:cmd_show` | `engine.py:show_api` |
| `run <name> [--pages N \| --all]` | `cli.py:cmd_run` | `engine.py:run_api` |
| `data <name> [--limit N] [--all-columns]` | `cli.py:cmd_data` | `engine.py:get_rows` (leaves out `record_hash` unless `--all-columns`) |
| `query "<SQL>"` | `cli.py:cmd_query` | `engine.py:run_query` |
| `export <name> --csv\|--json\|--parquet [path]` | `cli.py:cmd_export` | `engine.py:export_api` |
| `remove <name>` | `cli.py:cmd_remove` | `engine.py:footprint`, ask, `engine.py:api_host`, `engine.py:remove_api`, `engine.py:release_key` (host key kept while another saved API uses the host) |
| `key set <api or host> [--key-env VAR] [--key-in P]` | `cli.py:cmd_key_set` | `engine.py:key_target`, `engine.py:set_key` -> (`keys.py:locate`) -> `keys.py:store` (user = host) |
| `key test <api or host>` | `cli.py:cmd_key_test` | `engine.py:key_target`, `engine.py:check_key` -> `keys.py:request_status` |
| `key remove <api or host>` | `cli.py:cmd_key_remove` | `engine.py:key_target`, `keys.py:remove` (host entry, and an old per-API entry) |

Every handler except `init` starts with `config.py:load_or_init`, which writes the default config (via `config.py:init`) when none exists, then loads it and creates the data folder. `main` returns the handler's return value as the exit code (`cmd_probe` returns 1 when the API did not work). Everything the commands print is built in `cli.py`; `engine.py` only returns data (the TUI in Phase 4 calls the same functions).

## Call graph for `save` and `run`

```mermaid
flowchart TD
    cmd_save[cli.py:cmd_save] --> save_api[engine.py:save_api]
    save_api --> check_name[apis.py:check_name]
    save_api --> split[redact.py:split_secret_params]
    save_api --> probe[probe.py:probe]
    save_api --> cols[engine.py:columns_from_probe]
    cols --> unique_name[transform.py:unique_name]
    save_api --> pick[engine.py:_pick_key]
    save_api --> match[engine.py:_check_match: --match names must be columns]
    save_api --> conflict[engine.py:_match_conflict: table already matched differently]
    save_api --> write[apis.py:write]
    save_api --> save_md[report.py:save_markdown]
    cmd_run[cli.py:cmd_run] --> run_api[engine.py:run_api]
    run_api --> get_api[engine.py:get_api]
    get_api -->|built-in, first use| save_api
    get_api --> loadapi[apis.py:load]
    run_api --> fetch[engine.py:fetch_records]
    fetch --> get[engine.py:_get]
    get --> read_capped[probe.py:read_capped]
    fetch --> next_url[paginate.py:next_url]
    fetch --> differs[paginate.py:differs]
    run_api --> inspect[load.py:inspect]
    run_api --> transform[transform.py:transform]
    transform --> infer[schema.py:infer_type / date_order / date_note]
    transform --> flatten[transform.py:flatten]
    transform --> coerce[schema.py:coerce]
    run_api --> upsert[load.py:upsert]
    run_api --> update_fields[engine.py:_update_fields]
    update_fields --> write[apis.py:write]
    upsert --> build_ddl[schema.py:build_ddl]
```

`engine.py:run_api` order: `get_api` (a built-in API with no settings file is saved first by `save_api`) -> `engine.py:_stored_key` (an API with a `key_in` or secret names needs `keys.py:get(name, host)`: the API's variable, the host's variable, then the keychain (an old per-API entry moves to the host entry, then the host entry); a key shared by host adds the note "Using your saved key for <host>."; none found = error naming `lakepull key set`) -> `fetch_records` (the key is added to each request by `keys.py:apply`, same host only; follow the saved paging for up to `--pages`; page 1 failing raises, a later failure keeps what was fetched; stops on an empty page, a page with nothing new, or no next address) -> `load.py:inspect` (the table's columns and key column(s), if it exists; they win; a different `--match` is an error: `engine.py:_match_conflict`) -> `transform.py:transform` (flatten, key columns = the table's, else `--match`, else the id, else a hash; `schema.py:infer_type` / `date_note` for types, `schema.py:coerce`, de-duplicate on the whole key; its notes go to `RunResult.notes`) -> `load.py:upsert` (columns whose type became VARCHAR are altered first) -> `_update_fields` (new fields and columns changed to text go into the saved TOML). `--all` raises the page limit to a 10,000-page safety stop.

Inside `load.py:upsert`: create table if missing -> `ALTER TABLE ADD COLUMN` for new columns -> temp `_stage` table -> insert rows -> count keys already present (updated) -> BEGIN -> `INSERT ... ON CONFLICT DO UPDATE` -> `COPY _stage TO` Parquet -> COMMIT (ROLLBACK and delete the file on error).

Other engine functions: `list_apis` (settings files + `count(*)`, `max(ingested_at)` per table), `run_query` (`_tables_used` then read-only execute), `export_api` (`COPY (SELECT * ... ORDER BY ingested_at, key) TO`; `get_rows` uses the same order), `footprint` / `remove_api`. `apis.py` reads and writes `<config dir>/apis/<name>.toml`.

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

## Key flow (`save` and `probe`)

```mermaid
flowchart TD
    cmd[cli.py:cmd_save / cmd_probe] --> env[cli.py:_key_from_env: --key-env]
    cmd --> first[engine.py:save_api / probe.py:probe: first try, with the key only if --key-env AND --key-in]
    first -->|outcome auth| get[cli.py:_get_key: --key-env, stored key, or hidden prompt cli.py:_ask_hidden]
    get -->|no terminal, no key| help[error: use --key-env]
    get --> find[cli.py:_find_place -> keys.py:locate: up to 9 requests]
    find --> second[save_api / probe again, with keys.Key]
    second --> apply[probe.py:_Client.get -> keys.py:apply]
    second --> store[engine.py:save_api -> keys.py:store: keychain, else tells the user to set LAKEPULL_KEY_NAME]
    store --> write[apis.py:write: key_in only]
```

`keys.py` holds `Placement`/`Key`, `host_of`, `apply` (key into headers or the address at send time), `locate` (placement search), `backend` (which keychain, and whether it answers), `get`/`store`/`remove` (environment variable, keychain; the keychain user is the host, so every saved API on a host shares one key). `redact.py:scrub` removes a known key from error text. `engine.py:set_key` (`key set`) reuses `keys.py:locate` when nothing says where the key goes.

## Files

- `engine.py`: all command logic (no printing). `apis.py`: saved-API settings files and name rules.
- `schema.py`: `Column`, identifier quoting, name cleaning, type guessing, DDL, value coercion. `transform.py`: flatten, hash key, rows. `load.py`: table inspection and upsert.
- `http.py`: session with retries (used by `run`), and `classify` / `net_words`: a network error is a timeout, a dropped connection, a refused one, DNS or SSL, each with its own sentence (used by `probe`, `run` and `keys.py:request_status`).
- `errors.py`: `LakepullError`.
- `probe.py`: `ProbeResult`, the request budget client, outcomes and verdict.
- `analyze.py`: find the records array (also inside a one-item list: path `["0", "PostOffice"]`, `dig` reads a digit step as a list index), `answer_error` (status/success saying failure inside a 200 answer, shown in the verdict), measure fields. `text.py:plural`: "1 record" / "2 records". `paginate.py`: pagination hints and next-page addresses.
- `keys.py`: where a key goes, the keychain (user = host) and the `LAKEPULL_KEY_<NAME>` / `LAKEPULL_KEY_<HOST>` fallbacks. `snippets.py`: curl / Python / JavaScript code. `redact.py`: secret masking.
- `report.py`: terminal, Markdown and JSON renderers, report saving. `terms.py` + `terms.json`: term explanations.
