# lakepull

Pull data from public APIs into a local DuckDB file and Parquet files on your own machine. No server, no accounts.

## Install

Python 3.11 or newer.

```
pipx install .
```

To update an installed copy after pulling changes (this also installs Textual): `pipx install --force .`

## The screen: `lakepull`

Type `lakepull` with no command in a terminal to open a full-screen view (it fits 80x24). In a pipe or a script it prints the help instead; `lakepull --help` and every command work as before.

### Two modes

The mode is in `~/.config/lakepull/settings.toml` (`mode = "simple"` or `"developer"`, `language = "python" | "javascript" | "curl"`). Press `s` or click **Settings** to change it; the screen changes at once, without asking the API again. A missing or damaged file means Simple and Python.

- **Simple** (the default): plain words only. No status codes, JSON, CORS, content types, field types or timestamps. The tabs are Overview, Data, Ask and Code.
- **Developer:** the full report as before, with the tabs Report, Data, Query and Snippets. Tab 3 is the question tab in both modes (Ask in Simple, Query in Developer) and tab 4 is the code, so the number keys mean the same in both.

### First launch

When there is no `settings.toml` a 3-step welcome opens: what lakepull does; **Try an example** (it checks `https://api.postalpincode.in/pincode/110001` and shows the verdict and 3 rows right in the welcome, with **Save this example** to keep it as a card); and "Are you new to APIs?" with **Yes, keep it simple** / **No, show me all**. **Skip** is on every step and also writes the file, so the welcome shows once. Finishing or skipping always lands on the Home dashboard. Help (`?`) and Settings have **Show the welcome again**.

### Home

Home is a dashboard.

- One summary line: how many APIs you saved, how many rows in all, and how many "need attention" (a missing key, or a last check that failed). A failed `run` is not recorded anywhere, so it does not show up here.
- A grid of cards, one per saved API (1 per row under 100 columns, 2 up to 139, 3 from 140). Each card: the name; a mark and one word: ✓ Working, ✗ Not working, ! Needs a key, ! Not checked; what it returns ("21 items, PostOffice", from the last check); rows stored; "updated 2 min ago" (the later of the last load and the last check); **Open** and **Refresh** (checks the API again and redraws the card; it does not load rows). Arrow keys move between the cards and their buttons. With no saved APIs there is one card that says what to do, with **Try the example**.
- Below: the box, then **Try the example** and **Settings**. Your data folder is shown in Settings.
- The big box is already focused. Paste an address (starting with `http://` or `https://`) and press Enter to check it. Type a saved API's name and press Enter to open it. Up and Down walk through saved names that match what you typed.

### Workspace

- **Left:** **Home** at the top, then a "Saved APIs" heading and your saved APIs. Arrow keys move, Enter opens one.
- **Overview** (Simple): a tick or cross and one plain verdict (works / needs a key / not working); a few sentences (how many items, what they are called, the first 6 field names, whether it sends everything at once or in pages, how fast); a table of the first 5 real records (top-level fields only, up to 6 columns, values cut to 25 characters, "... N more"); warnings (slow, request limit, always-empty fields) only when they apply; "Checked just now / 5 min ago".
  - Buttons for an address you just tried: **Save this API** (asks for a name; it saves the check you are looking at, it does not ask the API again), **Get the code** (opens Code), **Full report** (the developer report for this one API; **Back to the simple view** returns).
  - Buttons for a saved API: **Load data now** (fetches in the background, then "Loaded N rows."), **See the data**, **Get the code**, **Full report**.
  - **Add a key** appears (in both modes) when an API needs a key, whether you just tried its address or saved it. It opens a window: one sentence on what a key is, a hidden box, **Save key** / **Cancel**. The key goes to the keychain through the same code as `lakepull key set` (one key per host, shared by every saved API on it), lakepull finds where the key goes if nobody knows, and then checks the API again by itself. A key the server does not accept is not kept: the window stays open and says so. If you added the key to an address that is not saved yet, **Save this API** afterwards keeps where it goes (the key stays in the keychain).
  - **Change key / Remove key:** for a saved API that uses a key, the overview (and the top of the Developer report) shows "Key: stored in your keychain" with **Change key** and **Remove key**. **Change key** opens the same window; the new key is checked first and a key the server refuses leaves the old one in place. **Remove key** asks first and says that every saved API on the same website shares the one key (and names them); afterwards **Add a key** is back. A key that comes from a `LAKEPULL_KEY_...` environment variable is shown as such, without the buttons (the variable wins over the keychain, so change it in your shell). With no keychain the window says so in plain words, the button reads **Use key once** (the key is tried but not kept) and it explains the environment variable `LAKEPULL_KEY_<HOST>` (for `127.0.0.1`: `LAKEPULL_KEY_127_0_0_1`) to set before starting lakepull. The key is shown only as dots and is never printed, logged or written to a file. lakepull does not know the sign-up page of an API, so the window only says to look for "API", "Developers" or "Get a key" on its website.
- **Report** (Developer): the verdict, fields and explained terms. A saved API shows its latest saved report ("No report yet, press r to probe" if none).
- **Data:** the first 50 rows of a saved API's table, `record_hash` hidden, at most 6 columns at a time (fewer when they do not fit), with "columns 1-6 of 13  ·  c: choose" (the hint is left out when the line would not fit). `c` opens a checklist of the columns; Left / Right show the next or previous column; Enter on a row shows the whole record as a "field: value" list (Esc closes).
- **Code / Snippets:** copy-paste code (Python, JavaScript or curl; your default language first, buttons switch) for the API on screen. 
- **Export** (Data tab): **Save as CSV** and **Save as JSON** write the whole table (not just the 50 rows on screen) with the same code as `lakepull export`, into `~/Downloads` when it exists (a second export gets `-2`, `-3` ..., never over an old file), otherwise `<data folder>/exports/`. The screen then shows `Saved 5 rows: ~/Downloads/cats.csv` and `Open the folder: ~/Downloads` (your home folder written as `~`, so the line fits).
- **Ask / Query** (tab 3, a saved API with data): five ready-made questions built from the table's columns, in one row (a list under 104 columns): **How many rows**, **Newest 20**, **Count by …**, **Average of …**, **Find …**. A question that needs choices asks them one at a time in a small window (arrow keys and Enter pick, Esc cancels): **Count by** asks "Count by which column?" (the text columns); **Average** asks "Average of which number?" (the number columns), then "Grouped by?" (the text columns, or "nothing" for one answer over all rows), and answers with the average, lowest and highest; **Find** asks "Find in which column?" then "Containing what text?" (case does not matter, `%` and `_` are plain characters). In **Simple** mode a question runs at once: a table, and above it, in plain words with the columns you chose, what was asked ("You asked: the average, lowest and highest price for each kind.") and the number of rows. Numbers with decimals are shown rounded to 2 places (only on screen: the SQL and the data keep every digit). In **Developer** mode there is a SQL box (Enter runs it, the result table is below, errors are the engine's own message) and the same buttons fill the box with their SQL instead of running it. Only one `SELECT` is allowed (DuckDB's own parser decides; `DELETE`, `DROP`, `COPY`, `PRAGMA`, `ATTACH`, two statements in one go are refused with "Nothing was run"), the database is opened read-only with file access off (no `read_csv`), and at most 1000 rows are shown. `lakepull query` on the command line is unchanged.

The look: blocks of colour, not drawn lines. Primary buttons are filled with the accent colour, the others are a slightly lighter block; whatever has focus (a button, list item, tab, table row) is bold dark text on a light background, and a focused box gets lighter. Windows, cards and the verdict are lighter panels; behind a window the screen is dimmed. The only line is the edge of the sidebar. Green means working, yellow needs a key, red not working, everywhere.

Every screen ends with one line saying what to do next ("Next: press Save this API to keep it, ..."), above the bottom line: where you are, its rows, last run, whether its key is stored, then `? help  q quit` (`ctrl+q quit` while the box has focus). Probes, loads and reads run in the background, so the screen never freezes. A saved API's overview comes from a `.json` file saved next to each report; an API probed before this version shows "has not been checked yet" until you press `r`.

| Key | Does |
| --- | --- |
| `Enter` (Home) | open what is in the box |
| `Up` / `Down` (Home) | in the box: pick a saved name that matches. `Up` with an empty box goes to the first button of the last row of cards; `Down` from the last row of cards goes back to the box |
| `Tab`, `Shift+Tab` | move between the parts of the screen |
| arrow keys (on a button or card) | move to the button beside it, or the row above / below; `Enter` presses |
| arrows, `PgUp` / `PgDn`, `Home` / `End`, mouse wheel | scroll the report, code, help and record windows |
| `Enter` / `c` / `Left` `Right` (Data tab) | whole row / choose columns / next or previous column |
| `1` `2` `3` `4` (workspace) | the tabs, left to right |
| `Enter` (SQL box, Developer) | run the SELECT |
| `r` (workspace) | check again: the open API, or the last address you tried |
| `Esc` (workspace) | back to the list; `Esc` again, or `h`, goes Home |
| `h` (workspace) | Home |
| `s` | settings |
| `Esc` (Home) | leave the box, so `q`, `s` and `?` work; `/` goes back to it |
| `?` or `F1` | help (`?` types a question mark when the box already has text) |
| `q` | quit (`Ctrl+Q` works even inside the box) |

## Check an API first: `probe`

Found a free API and want to know if it works? No setup needed:

```
lakepull probe https://api.openbrewerydb.org/v1/breweries
lakepull probe https://example.com/api/items --pages 3
lakepull probe https://example.com/api/items --header "X-API-Key: your-key"
lakepull probe https://example.com/api/items --json
```

It sends at most `--pages` + 1 requests (`--pages` is 1 to 5, default 2), waits at most 20 seconds per request (one retry, only if the request timed out), and stops at once on a 429. It handles JSON APIs only; anything else gets a "not supported yet" message.

You get a short verdict (does it work, is a key needed, what comes back), then details: fields and how often they are empty, where the records are, how paging works (each finding marked *confirmed* or *guessed*), rate-limit headers, whether a web page can call it (CORS), an explanation of the technical terms used, and copy-paste curl, Python and JavaScript code. The report is printed, saved as Markdown in `reports/` inside the data folder, and its path is printed. `--json` prints the raw result instead. If a response takes over 3 seconds the verdict says "Slow".

Exit codes of `probe`:

| Code | Meaning |
| --- | --- |
| 0 | The probe ran and saved a report. This includes 401, 403, 404, an empty list and a non-JSON answer: read the verdict to see what happened. |
| 1 | It could not probe at all: DNS failure, connection refused, secure-connection (SSL) failure, an invalid URL, or a timeout after the retry. |
| 2 | Wrong usage, such as a malformed `--header` or `--pages 9`. |

Header values (and `?api_key=...` address parameters) are never printed or saved when the name contains `key`, `token`, `secret`, `password`, `authorization` or `cookie`, or when the value looks like a key: a known prefix (`sk_`, `pk_`, `ghp_`, `github_pat_`, `AKIA`, `xox`, `Bearer`) or 32 or more unbroken letters and digits. The copy-paste code reads them from environment variables. A short or oddly shaped key under an innocent name would still show.

## Saved APIs

Every table, report and query belongs to a named API you saved.

```
lakepull save cats https://catfact.ninja/facts     # probe it, show the verdict, save the settings
lakepull list                                      # saved APIs: URL, last run, row count
lakepull show cats                                 # the saved settings and the path of the latest report
lakepull run cats --pages 2                        # pull into the DuckDB table "cats" + a Parquet snapshot (default 5 pages)
lakepull run cats --all                            # every page until the API runs out (warns: can be many requests)
lakepull data cats --limit 5                       # first rows of that table, oldest load first, then by key (record_hash hidden; --all-columns shows it)
lakepull query "SELECT count(*) FROM cats"         # read-only SQL; the output starts with the tables it used
lakepull export cats --csv                         # or --json / --parquet; same order; optional file or folder after it
lakepull remove cats                               # deletes the settings; asks before deleting data
```

`save` takes the same `--header` and `--pages` options as `probe`. `save <name> <url> --match field1,field2,...` names the fields that together identify a record (for example `--match station,pollutant_id,last_update`): they become a composite key instead of `record_hash`, so a record with the same values in all of them updates its row and any difference makes a new row. A record with one of them empty is skipped. `save <name> <url> --dates day-first|month-first` stores how `DD-MM-YYYY` style dates are read in the API's settings: date-like text then becomes a `TIMESTAMP` even when `04-12-2026` could be either order (a value that does not fit that order keeps the column as text, with a note). Without it lakepull converts only when the order is certain. Like `--match`, it applies to a table's columns only when the table is created: an existing column keeps its type. When `save --replace` changes `--dates` and the table already exists, `save` says so and prints the exact `remove`, `save` and `run` commands to rebuild it. A table's matching cannot change once it exists; `--replace --match` with a different set stops and tells you to `remove` first. `save <name> <url> --replace` probes again and overwrites the saved settings (the table and its data are kept); without `--replace`, saving an existing name is refused. Names are lowercase letters, digits and underscores, starting with a letter (at most 40 characters); the name is also the table name.

- **Settings file:** `<config folder>/apis/<name>.toml` (Linux: `~/.config/lakepull/apis/`): address, non-secret headers, where the records are, how paging works, the detected fields and types, and the primary key. Secrets are never written: secret headers and `?api_key=`-style parameters are left out (only their names are kept), the key is kept separately (see API keys below).
- **Rows:** `run` updates rows that match on the `--match` fields, or else on the primary key (an `id`, `_id`, `uuid` or `guid` field that was never empty in the probe). Without one (`show` says so in plain words) records are matched by their full content: identical records are stored once, and a changed record becomes a new row while the old row stays.
- **Fields:** a nested object becomes columns one level deep (`address.city` is `address_city`); anything deeper, and lists, are stored as JSON text. If a later run finds new fields, columns are added, the saved field list is updated, and `run` says so. Old values are never overwritten with NULL because a field is missing. If a value does not fit its column's type, the column is changed to text (existing values kept as text) and `run` prints `column X changed to text because of value Y`. The exception: a decimal in a whole-number column makes it `DOUBLE` (`column X changed from whole numbers to decimal numbers`), not text; only non-numbers make text. A key column cannot be changed: that run stops and writes nothing.
- **Missing values and types:** `NA`, `N/A`, `n/a`, `-`, `--`, `null`, `None` and empty text count as empty (NULL) in number, true/false and date columns, so they do not stop a column being numeric. A text column keeps them as written. Numbers written as text (`"19"`, `"4.5"`) become numbers, except with a leading zero, over 15 digits, or in a column whose name looks like an identifier: one whole part of the name (split on `_`, `-`, space and camelCase) is `id`, `code`, `pin`, `pincode`, `zip`, `phone`, `mobile`, `contact`, `account`, `aadhaar`, `ifsc` or `uid` (list in `schema.py:ID_WORDS`). `station_id`, `stationId` and `pin_code` stay text; `paid`, `valid` and `shipping` do not. The run-together names `userid`, `mobileno`, `phoneno`, `contactno`, `accountno`, `regno`, `rollno`, `pinno`, `aadhaarno`, `empid` and `custid` are listed too (exact names only). When offset paging repeats more than 10% of a run's records, `run` adds a note: the data probably changed while paging; use a bigger page size such as `limit=500`. `show` lists the real column types of the table once it exists. `DD-MM-YYYY` and `DD/MM/YYYY` (optional `HH:MM` or `HH:MM:SS`) become `TIMESTAMP` only when the order is certain: some day is above 12 in the column, or another date column of the API proves it. Otherwise the column stays text and `run` prints a note saying why (fetch more pages to settle it).
- **Example:** `breweries` (OpenBreweryDB) is saved the first time you use it, by the same logic as `save`. Data already in a `breweries` table keeps working.
- `export` never overwrites a file you name. Without a path it writes `<data folder>/exports/<name>.<format>`, replacing an earlier export.

`run`, `query`, `probe` and the commands above create the config and the data folder on first use, so `init` is optional. `run` fetches 5 pages (`default_pages` in the config) unless you give `--pages N` or `--all`, and stops with an error if one answer is over 5 MB. `query` opens the database read-only.

## Where files live

Locations come from `platformdirs`.

| What | Linux |
| --- | --- |
| Config | `~/.config/lakepull/config.toml` |
| Screen settings | `~/.config/lakepull/settings.toml` |
| DuckDB file | `~/.local/share/lakepull/lakepull.duckdb` |
| Parquet | `~/.local/share/lakepull/lake/<name>/year=YYYY/month=MM/day=DD/batch_<timestamp>_<id>.parquet` |
| Reports | `~/.local/share/lakepull/reports/<name>/` (from `save`), `reports/` (from `probe`): a `.md` and a `.json` twin |
| Exports | `~/.local/share/lakepull/exports/` |

The `year=/month=/day=` folders use UTC dates, not your local date.

On Windows `platformdirs` picks the matching per-user folders (not tested yet).

Each run writes a new Parquet snapshot; the DuckDB table holds the deduplicated data.

The config is TOML. `lakepull init` writes it with the defaults and never overwrites an existing file. A bad or unreadable config is an error, not a fallback to defaults. To store data elsewhere, set `data_dir` to an absolute path (a leading `~` is expanded).

## API keys

You never put a key in a file. When `probe` or `save` gets a 401 or 403 in a terminal, lakepull asks: *This API needs a key. Paste it (it will be hidden), or press Enter to skip.* It then finds where the key goes by trying, in order, the header `Authorization: Bearer`, the header `X-API-Key`, then the query parameters `api_key`, `api-key`, `apikey`, `key`, `appid`, `access_key`, `token` (at most 9 requests, stopping at the first success) and says which one worked.

```
lakepull save nasa "https://api.nasa.gov/planetary/apod?count=5"      # asks for the key (hidden)
export MY_KEY=...; lakepull save nasa <url> --key-env MY_KEY          # no terminal (scripts, CI): name the variable
lakepull save nasa <url> --key-env MY_KEY --key-in query:api_key      # skip the search: header:<Name> or query:<name>
lakepull key set nasa                  # (re)enter the key; name a saved API or a host (api.data.gov.in)
lakepull key test nasa                 # one request: does the API accept the stored key?
lakepull key remove nasa               # delete it (every saved API on that host loses it)
```

- **Where it is kept:** the system keychain (service `lakepull`, user = the host, for example `api.data.gov.in`), through the `keyring` library. The saved settings file records only where the key goes (`key_in = "header:X-API-Key"`). One key per host: every saved API on that host reuses it (`Using your saved key for api.data.gov.in.`), while where the key goes (`key_in`) is saved per API. Keys stored per API by earlier versions keep working and move to the host entry when first read. `lakepull run` uses the stored key; `lakepull show` says where it is found, never what it is.
- **No keychain on this machine** (a server, no desktop session, locked): lakepull says so and names the backend problem. The key is then not stored anywhere, never in a plain file. Set the environment variable `LAKEPULL_KEY_<NAME>` (for `nasa`: `LAKEPULL_KEY_NASA`) or `LAKEPULL_KEY_<HOST>` (for `api.data.gov.in`: `LAKEPULL_KEY_API_DATA_GOV_IN`, shared by every API on it) in your shell, and `run` reads it. That variable is also read when a keychain exists, and wins over it.
- **Code snippets** in reports read the key from `LAKEPULL_KEY_<NAME>` and print the `export` line that sets it.
- **Hidden everywhere:** the key is never printed, never in a report, the settings file or an error message. `--key-env` takes the variable's name, not the key.
- Removing an API with `lakepull remove` also deletes the stored key, unless another saved API on the same host still uses it. The key is only sent to the website of the API's address, never to a redirect elsewhere.

The built-in example needs no key.

## Tests

`pytest` runs the quick tests only (TUI tests are skipped), `pytest -m tui` runs only the TUI tests, `pytest -m ""` runs everything (what CI does).
