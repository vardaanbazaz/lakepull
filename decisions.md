# Decisions

Newest first.

### 2026-12-03 — Read-only connection for `query`
- **Decision:** `lakepull query` opens DuckDB with `read_only=True`; a missing DB file is a clear error.
- **Why:** The command is for reading. A typo or a pasted `DROP TABLE` cannot damage the data.
- **Alternatives considered:** Read-write connection (allows ad-hoc fixes, but any mistake is permanent).
- **Tradeoff accepted:** No writes through `query`. Cannot run while another process holds a write lock on the file.
- **Source:** `made-now`

### 2026-12-03 — Upsert through a temp staging table; Parquet in the same transaction
- **Decision:** Rows go into a temp `_stage` table, then `INSERT ... ON CONFLICT (pk) DO UPDATE` with explicit column lists. `COPY _stage TO` Parquet runs inside the same transaction.
- **Why:** Staging gives exact new vs updated counts (ids already in the table) and a single source for both outputs. Same rows in DB and Parquet; a failed Parquet write rolls the DB back.
- **Alternatives considered:** Counting `len(df)` (the old bug); two independent writes (can disagree).
- **Tradeoff accepted:** Rows are inserted into staging one by one with `executemany`; fine for thousands of rows, slow for millions.
- **Source:** `made-now`

### 2026-12-03 — Identifier handling: regex validation plus quoting; values as bind parameters
- **Decision:** Every table and column name passes `schema.ident()` (strict regex, then double-quoted). Values and the Parquet path use bind parameters.
- **Why:** Fixes the audit's unescaped f-string SQL. Source modules are trusted code, but validation costs nothing and stops mistakes in future sources.
- **Alternatives considered:** Quoting only (accepts odd names silently); trusting source modules.
- **Tradeoff accepted:** Column and table names limited to `[A-Za-z_][A-Za-z0-9_]*`, max 63 chars.
- **Source:** `made-now`

### 2026-12-03 — Config is strict: missing, malformed or unknown keys are errors (`~` handling updated)
- **Decision:** `config.toml` is read with `tomllib`. A missing file says "run `lakepull init`". Bad TOML, wrong types, out-of-range values, unknown keys and a relative `data_dir` raise `LakepullError`. `init` never overwrites an existing file. A leading `~` in `data_dir` is expanded with `Path.expanduser()` before the absolute-path check (changed later the same day; the first version rejected `~`).
- **Why:** The audit found config errors silently replaced by defaults, which put data in the wrong place. No relative paths was a stated requirement.
- **Alternatives considered:** Defaults when the file is missing (what the old code did).
- **Tradeoff accepted:** `run` and `query` fail until the user has run `init`. `sources` and `init` work without a config.
- **Source:** `made-now`

### 2026-12-03 — No pandas, no pyarrow: plain tuples and DuckDB for Parquet
- **Decision:** Records become tuples in schema order. Each column's `sql_type` drives coercion (`DOUBLE` to float, others to stripped text). DuckDB writes Parquet.
- **Why:** The old code needed pandas and pyarrow only to carry rows between steps. Dropping both removes two large dependencies and the memory they cost.
- **Alternatives considered:** Keep pandas DataFrames (the old design; heavy for a CLI installed with pipx).
- **Tradeoff accepted:** No DataFrame conveniences in transform. New column types need a branch in `schema.coerce`.
- **Source:** `made-now`

### 2026-12-03 — Source layout: one module per source, dict registry, no base class
- **Decision:** `lakepull/sources/<name>.py` defines `NAME`, `TABLE`, `COLUMNS`, `fetch(session, pages, timeout)`. `sources/__init__.py` holds a plain dict registry.
- **Why:** Requested. A base class designed from one source would be a guess; extract it once three real sources exist.
- **Alternatives considered:** Abstract base class now; plugin entry points.
- **Tradeoff accepted:** Shared behaviour (pagination loops) is copied per source until the third one exists.
- **Source:** `made-now`

### 2026-12-03 — Loopback HTTP server for fetch tests instead of an HTTP-mocking library
- **Decision:** Tests start a throwaway `http.server` on 127.0.0.1 with scripted responses and point the source URL at it.
- **Why:** Retry and backoff run inside urllib3's adapter, which mocking libraries bypass. A real loopback server tests the actual retry code with no external network and no extra dependency.
- **Alternatives considered:** `responses` / `requests-mock` (skip the retry path); patching `Session.get`.
- **Tradeoff accepted:** Tests bind a local port.
- **Source:** `made-now`

### 2026-12-03 — Stack: requests + urllib3 Retry, duckdb, platformdirs, argparse, hatchling
- **Decision:** `requests` with `Retry` (429/5xx, backoff, GET only) kept from the old code. `argparse` for the CLI. `hatchling` as build backend. Dependency ranges: `requests>=2.31,<3`, `duckdb>=1.1,<3`, `platformdirs>=4,<5`.
- **Why:** Retry design was on the audit's keep list. Standard library covers the CLI. Ranges cap at the next major version, which is where breaking changes are expected; duckdb 2.x is already current.
- **Alternatives considered:** `click`/`typer` (extra dependency for four commands); `httpx` (no gain here); `setuptools`.
- **Tradeoff accepted:** A new major release of a dependency needs a manual range bump.
- **Source:** `made-now`

### 2026-12-03 — No pagination stop on short pages; default page limit from config
- **Decision:** Pagination stops on an empty page or at the page limit. The limit is `--pages`, else `default_pages` (5) from the config. A non-list body is an error.
- **Why:** An API that caps `per_page` would return short pages; stopping on length would truncate silently. The old code had no bound without `--max-pages`.
- **Alternatives considered:** Stop when `len(page) < per_page` (saves one request, risks truncation).
- **Tradeoff accepted:** One extra request when the data ends exactly inside the page limit.
- **Source:** `made-now`

### 2026-12-03 — No scheduled CI job; tests only
- **Decision:** One workflow runs pytest on push and pull_request, Python 3.11 and 3.14, `permissions: contents: read`.
- **Why:** The audit showed the old scheduled ingest never saved data. Requested scope is tests only.
- **Alternatives considered:** Scheduled ingest with artifact upload (deferred).
- **Tradeoff accepted:** No automatic data collection.
- **Source:** `made-now`
