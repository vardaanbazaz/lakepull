# Flow

## Entry points

- Console script `lakepull` -> `lakepull/cli.py:main` (also `python -m lakepull.cli`).
- `lakepull` with no command -> `cli.py:main` -> `tui/app.py:LakepullApp.run` when stdin and stdout are terminals; otherwise it prints the help.
- No server, routes or background jobs (the TUI's workers are threads inside the one process).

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
| `key remove <api or host>` | `cli.py:cmd_key_remove` | `engine.py:remove_key` -> `key_target`, `keys.py:remove` (host entry, and an old per-API entry), `apis_on_host`, `keys.get` (a variable that still holds a key) |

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
    analyze_ --> preview_rows[analyze.py:preview_rows]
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

## Call graph for the TUI (`lakepull` with no command)

```mermaid
flowchart TD
    main[cli.py:main] -->|no command, terminal| app[tui/app.py:LakepullApp]
    main -->|no command, no terminal| help[print_help]
    app --> init[app.py:__init__ -> config.py:load_settings]
    app --> mount[app.py:on_mount -> refresh_view, go_home]
    mount -->|no settings.toml| wel[app.py:show_welcome -> WelcomeScreen]
    wel -->|Try an example| ex[WelcomeScreen.try_example worker -> probe_view, simple.verdict / preview]
    wel -->|Save this example| sx[WelcomeScreen.save_example -> app.py:save_named]
    wel -->|any way out incl. Skip| fin[app.py:finish_welcome -> apply_settings, go_home]
    set[s / Settings button: SettingsScreen] --> apply[app.py:apply_settings]
    apply --> save_s[config.py:save_settings]
    apply --> rv[app.py:refresh_view]
    mount --> lh[app.py:load_home worker]
    lh --> db[app.py:db: one lock around DuckDB work]
    db --> la[engine.py:list_apis]
    db --> dash[engine.py:dashboard]
    dash --> la
    dash --> spd[engine.py:saved_probe]
    dash --> lp[engine.py:_last_probe -> latest_report]
    dash --> ks[engine.py:key_state -> keys.py:get]
    lh --> fc[app.py:fill_cards -> app.py:card per Card]
    fc -->|Open| ew
    fc -->|Refresh| rc[app.py:refresh_card worker -> probe_view] --> lh
    box[HomeInput: Enter / Try the example button] --> sub[app.py:on_input_submitted -> submit_home / try_example]
    sub --> ew[app.py:enter_workspace worker]
    ew -->|saved API| open_api[app.py:open_api worker]
    ew -->|address| probe[app.py:probe worker]
    sidebar[sidebar Enter: on_list_view_selected] -->|Home item| mount
    sidebar --> open_api
    open_api --> sr[engine.py:saved_report -> latest_report]
    open_api --> sp[engine.py:saved_probe: the .json twin]
    open_api --> rows[engine.py:get_rows limit 50]
    open_api --> ks
    refresh[r: action_refresh] --> probe
    probe --> pv[engine.py:probe_view]
    pv --> pr[probe.py:probe -> analyze.py:preview_rows]
    pv --> sm[report.py:save_markdown writes .md and .json / to_markdown]
    pv -->|saved name| keys[keys.py:get]
    probe --> rv
    open_api --> rv
    rv --> ov[app.py:render_overview -> tui/simple.py: verdict, why, preview, warnings, checked, next_step]
    rv --> code[app.py:render_code: ProbeResult.snippets in the chosen language]
    rows --> sd[app.py:set_data -> render_table: at most 6 columns from col_at]
    dk[Data tab: c / Left Right / Enter] --> cd[action_columns -> ColumnsDialog -> after_columns -> render_table]
    dk --> sh[action_shift_cols -> render_table]
    dk --> rd[on_data_table_row_selected -> RecordDialog]
    arrows[arrow keys on a Btn] --> mv[app.py:action_move: nearest focusable that way, else scroll the page]
    save[Save this API button: SaveDialog] --> sn[app.py:save_named]
    sn --> sa[engine.py:save_api with probe_fn = the probe on screen]
    sa --> fs[app.py:finish_save worker -> open_api]
    load[Load data now button] --> ld[app.py:load_data worker]
    ld --> ra[engine.py:run_api quiet=True] --> la
    back[h / Esc: action_home, action_back] --> mount
    key[Add a key button b_key / b_key_dev] --> afk[app.py:ask_for_key worker -> keys.py:backend] --> kd[KeyDialog]
    kd -->|Save key / Enter| ak[app.py:add_key -> engine.py:add_key]
    ak --> loc[keys.py:locate, only when no place is known]
    ak --> pv2[engine.py:probe_view key=...]
    ak -->|server did not say auth| sk[engine.py:set_key saved API / keys.py:store by host for an address]
    ak --> rv
    chg[Change key b_kchange / b_kchange_dev] --> afk
    rmk[Remove key b_kremove / b_kremove_dev] --> ark[app.py:ask_remove_key worker -> engine.py:apis_on_host] --> rkd[RemoveKeyDialog]
    rkd -->|Remove key| rk[app.py:remove_key worker -> engine.py:remove_key] --> rv
    om[open_api, add_key, remove_key] --> kw[app.py:key_states -> engine.py:key_state, key_where]
    q[Query tab: preset button] --> ps[app.py:preset -> AskDialog, one step at a time] --> us[app.py:use_sql]
    us -->|Simple| rs[app.py:run_sql worker]
    us -->|Developer| fill[fill q_box]
    box2[q_box Enter] --> rs
    rs --> rq[engine.py:run_query select_only=True -> _check_select]
    ps --> ask[ask.py: how_many / newest / count_by / average_by / find]
    open_api --> tc[engine.py:table_columns]
    exp[Save as CSV / JSON] --> ed[app.py:export_data worker] --> ea[engine.py:export_api]
    up[HomeInput Up, empty box] --> flc[app.py:focus_last_card]
```

Views in a `ContentSwitcher`. **Home** (`#home`): `#summary`, the `#cards` grid (one card per `engine.Card`: name, status mark and word, returns, rows and updated, **Open** / **Refresh**; with no saved APIs one card with **Try the example**; class `cols2`/`cols3` set by `fit_width` from the screen width), `#hint`, the box (`HomeInput`, focused on open), **Try the example** and **Settings**. **Workspace** (`#workspace`): a sidebar `ListView` (the `@home` item, a disabled "Saved APIs" heading, then `apis/*.toml` names) and tabs. Report pane (`#report`): a `#status` line, then either `#overview` (Simple: verdict, sentences, buttons, preview `DataTable`, warnings, "Checked ...") or `#full` (the Markdown report; Simple shows it only after **Full report**, with **Back to the simple view**). Tabs, keys 1-4 in both modes: Simple = Overview, Data, Ask, Code; Developer = Report, Data, Query, Snippets (tab id `query` is Ask / Query). **Query tab** (`#q_pane`): `#q_intro`, the SQL box `#q_box` (Developer only), five question buttons `#q_presets` (shown when the open API has a table: `app.cols`; class `wide` from 104 columns, set by `fit_width`: one row, else a list), `#q_said` ("You asked: ..." and, on the next line, the row count; decimals in `#q_table` are shown rounded to 2 places by `app.py:_shown`), `#q_err`, the result `#q_table`. **Data tab**: `#export_row` (Save as CSV / JSON, shown with rows) and `#export_note` (`Saved N rows: <path>` and `Open the folder: <folder>`). **Add a key**: `#b_key` (Simple overview buttons) and `#b_key_dev` (top of the Developer report), shown when the probe on screen says `auth` or a saved API's key is missing (`app.key_where == "missing"`). Otherwise, for a saved API that uses a key, `#key_box` (overview) and `#key_box_dev` (above the report) show "Key: stored in your keychain" with **Change key** (the same `KeyDialog`, titled "Change the key") and **Remove key**; a key from an environment variable gets the line only. `#status` shows `app.status_text` in both modes and `app.dev_status` (the report's own sentence) only in Developer mode; `show_status`, called by `refresh_view`, redraws it on a mode change. Empty message lines are `Line` widgets, which take no room. The Code/Snippets pane shows `ProbeResult.snippets[lang]` with language buttons. At the bottom, in `#footer`: `#next` (one line: what to do next; `simple.py:next_step` in Simple) and `#bar` (where, rows, last run, key state, then `? help  q quit`, or `ctrl+q quit` while an `Input` has focus; `app.py:refresh_keys` on focus and blur).

`refresh_view` is the one place that redraws the workspace from what the app holds (`result`, `report_md`, `note`, `rows`, settings): it sets the tab labels and which tabs show, the overview, the Code pane and the next line. A mode or language change calls it with no probe. `enter_workspace`, `open_api`, `probe`, `load_home`, `finish_save` and `load_data` are Textual workers: engine calls go through `asyncio.to_thread`, DuckDB ones through `app.py:db` (one lock). They show "Checking ..." (Simple) / "Probing ..." (Developer) / "Fetching ..." in `#status` while waiting, and an engine error (`LakepullError`) as its own sentence (any other exception as "Something went wrong: ..."). Windows (`ModalScreen`): `HelpScreen`, `WelcomeScreen` (3 steps; step 2 probes the example in the window), `SettingsScreen` (two `RadioSet`s, the data folder), `SaveDialog` (name input; `app.py:save_named` returns a plain problem sentence or ""), `KeyDialog` (hidden input; `app.py:add_key` returns a plain problem or ""; Save key / Use key once, Cancel), `AskDialog` (steps shown one at a time: an `OptionList` to pick from with Enter, or a text box; returns the answers in order, `None` for "nothing"), `RemoveKeyDialog` (asks before deleting the host's key, names the saved APIs that share it; Cancel has focus), `ColumnsDialog` (Data tab column checklist), `RecordDialog` (one row as field: value). All styles are in `LakepullApp.CSS`. Every button is a `Btn`: arrow keys run `app.py:action_move` (allowed in windows too). While one is open `check_action` turns off every app key except Ctrl+Q.

Keys: `Tab` / `Shift+Tab` move focus. Home: `Enter` open the box, `Up`/`Down` suggest saved names, `Esc` leave the box, `/` back to it. Workspace: `1`-`4` tabs (`action_tab`, how many depends on the mode), `r` probe again, `h` Home, `Esc` sidebar then Home. Data tab: `c` columns, Left/Right `action_shift_cols` (bound on `DataView`), Enter a record. Query tab: Enter in `#q_box` runs it; key `3` focuses the first question button, not the box (a box would swallow the next number key). Home: `Up` in an empty box -> `focus_last_card`; `Down` from the last card row -> the box (`action_move`). Buttons: arrows `action_move`. Everywhere: `s` settings, `?` / `F1` help, `q` quit (`action_quit_key`; Ctrl+Q always).

**Settings file:** `config.py:settings_file` = `<config dir>/settings.toml` (`mode`, `language`). Missing = first launch (welcome). Written by `finish_welcome` and `apply_settings`.

## Files

- `engine.py`: all command logic (no printing). `apis.py`: saved-API settings files and name rules.
- `schema.py`: `Column`, identifier quoting, name cleaning, type guessing, DDL, value coercion. `transform.py`: flatten, hash key, rows. `load.py`: table inspection and upsert.
- `http.py`: session with retries (used by `run`), and `classify` / `net_words`: a network error is a timeout, a dropped connection, a refused one, DNS or SSL, each with its own sentence (used by `probe`, `run` and `keys.py:request_status`).
- `errors.py`: `LakepullError`. `tui/app.py`: the Textual app, Home, workspace and windows (calls `engine.py` and `config.py` settings). `tui/simple.py`: the plain-words text for Simple mode (no Textual). `ask.py`: the five ready-made questions as `(SQL, plain sentence)`; no Textual, no database. `engine.py:run_query(select_only)`, `table_columns`, `add_key`, `probe_view(key=)`, `save_api(place=)`. `engine.py:dashboard` / `Card` / `key_state`: the Home dashboard (`home_info` is kept but no longer used by the screen); `saved_probe` / `suggest_name`: Simple mode data.
- `probe.py`: `ProbeResult`, the request budget client, outcomes and verdict.
- `analyze.py`: find the records array (also inside a one-item list: path `["0", "PostOffice"]`, `dig` reads a digit step as a list index), `answer_error` (status/success saying failure inside a 200 answer, shown in the verdict), measure fields. `text.py:plural`: "1 record" / "2 records". `paginate.py`: pagination hints and next-page addresses.
- `keys.py`: where a key goes, the keychain (user = host) and the `LAKEPULL_KEY_<NAME>` / `LAKEPULL_KEY_<HOST>` fallbacks. `snippets.py`: curl / Python / JavaScript code. `redact.py`: secret masking.
- `report.py`: terminal, Markdown and JSON renderers, report saving (`save_markdown` writes the `.md` and a `.json` twin). `terms.py` + `terms.json`: term explanations.
