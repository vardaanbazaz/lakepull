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
lakepull data cats --limit 5                       # first rows of that table, oldest load first, then by key
lakepull query "SELECT count(*) FROM cats"         # read-only SQL; the output starts with the tables it used
lakepull export cats --csv                         # or --json / --parquet; same order; optional file or folder after it
lakepull remove cats                               # deletes the settings; asks before deleting data
```

`save` takes the same `--header` and `--pages` options as `probe`. `save <name> <url> --replace` probes again and overwrites the saved settings (the table and its data are kept); without `--replace`, saving an existing name is refused. Names are lowercase letters, digits and underscores, starting with a letter (at most 40 characters); the name is also the table name.

- **Settings file:** `<config folder>/apis/<name>.toml` (Linux: `~/.config/lakepull/apis/`): address, non-secret headers, where the records are, how paging works, the detected fields and types, and the primary key. Secrets are never written: secret headers and `?api_key=`-style parameters are left out (only their names are kept), so an API that needs a key cannot be run until key support arrives (Phase 3b).
- **Rows:** `run` updates rows that match on the primary key (an `id`, `_id`, `uuid` or `guid` field that was never empty in the probe). Without one (`show` says so in plain words) records are matched by their full content: identical records are stored once, and a changed record becomes a new row while the old row stays.
- **Fields:** a nested object becomes columns one level deep (`address.city` is `address_city`); anything deeper, and lists, are stored as JSON text. If a later run finds new fields, columns are added, the saved field list is updated, and `run` says so. Old values are never overwritten with NULL because a field is missing. If a value does not fit its column's type, the column is changed to text (existing values kept as text) and `run` prints `column X changed to text because of value Y`. A key column cannot be changed: that run stops and writes nothing.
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

The built-in example needs no key. APIs that need one will read it only from an environment variable or a `.env` file, never from the config file or a saved API's settings (Phase 3b).
