# lakepull

Pull data from public APIs into a local DuckDB file and Parquet files on your own machine. No server, no accounts.

## Install

Python 3.11 or newer.

```
pipx install .
```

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
| DuckDB file | `~/.local/share/lakepull/lakepull.duckdb` |
| Parquet | `~/.local/share/lakepull/lake/<name>/year=YYYY/month=MM/day=DD/batch_<timestamp>_<id>.parquet` |
| Reports | `~/.local/share/lakepull/reports/<name>/` (from `save`), `reports/` (from `probe`) |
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
