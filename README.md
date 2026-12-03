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

## Commands

```
lakepull init                  # create the config file and data folder
lakepull sources               # list available sources
lakepull run breweries         # fetch, upsert into DuckDB, write Parquet
lakepull run breweries --pages 2
lakepull query "SELECT state, count(*) AS n FROM breweries GROUP BY state ORDER BY n DESC LIMIT 5"
```

`run`, `query` and `probe` create the config and the data folder on first use, so `init` is optional.

`run` fetches `default_pages` pages (from the config) when `--pages` is not given. `query` opens the database read-only.

## Where files live

Locations come from `platformdirs`.

| What | Linux |
| --- | --- |
| Config | `~/.config/lakepull/config.toml` |
| DuckDB file | `~/.local/share/lakepull/lakepull.duckdb` |
| Parquet | `~/.local/share/lakepull/lake/<source>/year=YYYY/month=MM/day=DD/batch_<timestamp>_<id>.parquet` |

The `year=/month=/day=` folders use UTC dates, not your local date.

On Windows `platformdirs` picks the matching per-user folders (not tested yet).

Each run writes a new Parquet snapshot; the DuckDB table holds the deduplicated data.

The config is TOML. `lakepull init` writes it with the defaults and never overwrites an existing file. A bad or unreadable config is an error, not a fallback to defaults. To store data elsewhere, set `data_dir` to an absolute path (a leading `~` is expanded).

## API keys

The current source needs no key. Sources that need one will read it only from an environment variable or a `.env` file, never from the config file.
