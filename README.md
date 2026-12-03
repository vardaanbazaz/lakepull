# lakepull

Pull data from public APIs into a local DuckDB file and Parquet files on your own machine. No server, no accounts.

## Install

Python 3.11 or newer.

```
pipx install .
```

## Commands

```
lakepull init                  # create the config file and data folder
lakepull sources               # list available sources
lakepull run breweries         # fetch, upsert into DuckDB, write Parquet
lakepull run breweries --pages 2
lakepull query "SELECT state, count(*) AS n FROM breweries GROUP BY state ORDER BY n DESC LIMIT 5"
```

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
