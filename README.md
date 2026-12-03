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

It sends at most `--pages` + 1 requests (`--pages` is 1 to 5, default 2), waits at most the config `timeout`, and stops at once on a 429. It handles JSON APIs only; anything else gets a "not supported yet" message.

You get a short verdict (does it work, is a key needed, what comes back), then details: fields and how often they are empty, where the records are, how paging works (each finding marked *confirmed* or *guessed*), rate-limit headers, whether a web page can call it (CORS), an explanation of the technical terms used, and copy-paste curl, Python and JavaScript code. The report is printed, saved as Markdown in `reports/` inside the data folder, and its path is printed. `--json` prints the raw result instead. Exit code is 0 when the API worked, 1 otherwise.

Header values with `key`, `token`, `secret`, `password`, `authorization` or `cookie` in the name (and the same kind of `?api_key=...` address parameters) are never printed or saved. The copy-paste code reads them from environment variables. Names are matched, values are not: a key sent in a header with an innocent name would show.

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

On Windows `platformdirs` picks the matching per-user folders (not tested yet).

Each run writes a new Parquet snapshot; the DuckDB table holds the deduplicated data.

The config is TOML. `lakepull init` writes it with the defaults and never overwrites an existing file. A bad or unreadable config is an error, not a fallback to defaults. To store data elsewhere, set `data_dir` to an absolute path (a leading `~` is expanded).

## API keys

The current source needs no key. Sources that need one will read it only from an environment variable or a `.env` file, never from the config file.
