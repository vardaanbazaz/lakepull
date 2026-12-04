# Decisions

Newest first.

### 2026-12-04 — Decimals widen to DOUBLE, run-together identifier names, paging-overlap note
- **Decision:** (1) In `transform.py`, a value that does not fit a whole-number column (not a key column) and is a number (`schema.py:is_number`: 2.5, "3.25", not a boolean or a missing word) makes the column `DOUBLE` (`Transformed.made_double`, `RunResult.made_double`, printed by `run`). Only a non-number makes it `VARCHAR`; a column that got a decimal and later a word ends as text. `load.py:upsert` alters an existing int column to `DOUBLE` the same way it already altered to text. A key column still cannot change type. (2) `ID_WORDS` (same module, `schema.py`) also lists the exact run-together names userid, mobileno, phoneno, contactno, accountno, regno, rollno, pinno, aadhaarno, empid, custid; they match as a whole part (so `userid`, `user_userid`; not `userids`). Supersedes the "run-together names are no longer caught" tradeoff of the whole-name-parts entry for those names. (3) `engine.py:run_api` adds a plain note when the saved paging is `offset`, more than one page was fetched, and key repeats in the batch (`Transformed.duplicates`) exceed 10% (`OVERLAP_SHARE`) of the fetched records: the data probably changed while paging, so records may also have been missed; use a bigger page size such as `limit=500`.
- **Why:** Requested. A decimal such as 2.5 turning a number column into text makes `avg()` fail for one odd value; seen on `airquality2`, where offset paging over live data returned 3 to 12 repeats in 50 records.
- **Alternatives considered:** Always widening to DOUBLE even for words (loses the word); counting only exact whole-record repeats (a match key repeat is what actually overwrites a row); trying to fetch missed records again (cannot know which).
- **Tradeoff accepted:** A BIGINT column that becomes DOUBLE can lose exactness above 2^53 for existing very large whole numbers. The 10% line is a rule of thumb; a smaller overlap is still silent beyond the existing "repeated a match" warning. Other run-together spellings (`userId` is split already; `usrid`, `mobno`) are not caught.
- **Source:** `made-now`

### 2026-12-04 — Identifier names match whole name parts; `save --replace` says what it cannot change
- **Decision:** (1) `schema.py:looks_like_id` splits a column name into parts (`_`, `-`, space, camelCase, digit runs; `stationID` is station + ID) and is true when any part, lower-cased, is in `ID_WORDS` (now a frozenset that also holds `id`). Supersedes the substring rule of "Identifier names stay text; `save --dates`...": `paid`, `valid`, `shipping`, `mapping`, `barcode_scan` are numbers again when their text is digits; `userid` and `pincode_no` style run-together names match only if the whole run is a listed word (`pincode` is). (2) After `save --replace`, when `dates` changed and the table already exists, `save` prints a Note (`SaveResult.notes`) saying the setting is saved but existing columns keep their types (a key column cannot change at all), and the exact commands: `lakepull remove <name>`, a `lakepull save ...` line rebuilt from the saved settings (url, headers, `--key-in`, `--match`, `--dates`), and `lakepull run <name>`. No note for a first save, an unchanged setting, or a missing table.
- **Why:** Requested. Substring matching hid numbers in `paid`/`valid`/`shipping`; a `--dates` change that silently did nothing was confusing (seen on `airquality2`).
- **Alternatives considered:** Matching the substrings again with an exception list (endless); rebuilding the table automatically (deletes data; `remove` asks for a reason); warning for `--match` too (it already stops with an error).
- **Tradeoff accepted:** Run-together names such as `userid`, `mobileno`, `pinno` are no longer caught: they become numbers when their text is digits. The rebuild command does not include secret headers (they are never saved) and assumes the key is already stored for the host.
- **Source:** `made-now`

### 2026-12-04 — Identifier names stay text; `save --dates`; `show` reads real types
- **Decision:** (1) `schema.py:looks_like_id(name)` (name ends in `id`, so `id`, `_id`, `pollutant_id`, `valid`; or contains a word of `schema.py:ID_WORDS`: code, pin, pincode, zip, phone, mobile, contact, account, aadhaar, ifsc, uid; any letter case) stops digit-only text becoming a number in that column. JSON numbers are untouched. This supersedes the "digit-only text is a number" part of the fixes-round entry for such names. (2) `save --dates day-first|month-first` is stored as `dates` in the API's TOML (`SavedApi.dates`) and passed to `transform`/`infer_type`/`coerce`. Set: date-like text becomes TIMESTAMP in that order even if ambiguous, but only when every value is valid in it, else text plus a note. Not set: unchanged (convert only when certain). (3) `show` prints the real column types when the table exists (`ShowResult.types`), the saved snapshot otherwise, and says which; it explains the dates setting in words.
- **Why:** Requested. Pincodes, phone numbers and ids written as text must not turn into numbers; some APIs are ambiguous for ever (all dates on the 4th) and the user knows the order. The saved field types go stale after the first `run`.
- **Alternatives considered:** Whole-word name matching (misses `pincode_no`, `userid`; the request said "contains"); a per-column `--text` flag (more typing); guessing the order from the locale (wrong silently); auto-converting an existing text column when `--dates` is added (a key column's type cannot be altered, and a copy of the table risks data).
- **Tradeoff accepted:** "contains" over-matches: `pin` is in `shipping`, `mapping`; `code` in `barcode`; names ending in `id` include `paid`, `valid`: those numeric-text columns stay text. `--dates` has no effect on a column that already exists in the table with another type: the table must be removed and loaded again. Month-first is now converted when asked.
- **Source:** `made-now`

### 2026-12-04 — Fixes round: 400 that asks for a key, drop vs timeout, `--match`, missing words, day-first dates
- **Decision:** (1) A 400 whose body text matches `authori[sz]ation|authori[sz]ed|api[-_ ]?key|key|token` (`keys.py:answer_wants_key`, first 2,000 bytes) is "needs a key" in `probe` (outcome `auth`, `auth.needed = yes`) and in `run`; `save`/`probe` then show the hidden prompt. Any other 400 stays `http_error`. (2) The network-error classifier moved from `probe.py` to `http.py` (`classify`, `net_words`) so `probe`, `run` and `key` share it. New outcome `dropped` (connection reset/aborted, broken pipe, cut answer) with its own text and exit code 1; only a real timeout says "did not answer in time" and only a timeout is retried. `run` errors now start "the request failed:" and give one sentence per kind. (3) `data` leaves out `record_hash` (SQL `EXCLUDE`) unless `--all-columns`, and says a column is hidden. `export` and `query` still show everything. (4) Missing-value words (`NA`, `N/A`, `n/a`, `-`, `--`, `null`, `None`, empty/blank, any case) are ignored by type detection and become NULL when coerced into a number, boolean or date column. A text column keeps them as written. Numbers written as text ("19", "4.5") are now detected as BIGINT/DOUBLE, except with a leading zero, more than 15 digits, or beyond BIGINT. (5) `DD-MM-YYYY` / `DD/MM/YYYY` (+ `HH:MM[:SS]`) become `TIMESTAMP` only when every value is a valid day-first date and the order is proven: a first number above 12 in the column, or in another date column of the same batch, or an existing TIMESTAMP column of the table. Otherwise text, and `Transformed.notes` says why (ambiguous, month-first, mixed, invalid), shown by `run`. `_update_fields` now syncs the saved field type with the table's real type. (6) `save --match a,b,c` (`SavedApi.match`, TOML `match = [...]`) makes those columns a composite PRIMARY KEY instead of `record_hash`. Names are checked against the API's columns (also accepted as the API writes them, `Station Name` -> `station_name`). `load.upsert` uses `ON CONFLICT (a, b, c)`. `TableInfo.keys` lists every key column. A record with any match field empty is skipped and counted. A table's matching cannot change: `save --replace --match` with a different set, or `run` on such a table, stops with the `remove` step.
- **Why:** Requested (all six). data.gov.in answers `{"error": "Authorization field missing"}` with 400; its numbers arrive as text with `"NA"` for gaps, so `avg(avg_value)` failed (DuckDB has no `avg(VARCHAR)`); its dates are `04-12-2026 14:00:00`; it has no id, so a hash of the whole record made every changed reading a new row.
- **Alternatives considered:** Treating every 400 as auth (hides real "bad parameter" errors); NULL-ing missing words in text columns too (loses real values: `NA` is Namibia's country code, `None` is a word); parsing numbers from text only when the column also holds a missing word (the type would flip between runs); guessing day-first for ambiguous dates (a silent wrong date is worse than text); hashing only the `--match` values into `record_hash` (one hidden column, nothing to query or join on); altering the primary key of an existing table (DuckDB cannot; copying the table is a data-loss risk).
- **Tradeoff accepted:** Columns of digits written as text (phone numbers, pincodes, ids without a leading zero) are now numbers in new tables (existing tables keep their types); a later `4.5` in a column first seen as whole numbers turns it to text (no value lost). Dates are not converted when the first batch is ambiguous, and an existing text column stays text even if a later batch settles the order. Month-first dates are never converted. `record_hash` is hidden only in `data`.
- **Source:** `made-now`

### 2026-12-04 — Singular and plural wording everywhere ("1 record", "2 records")
- **Decision:** One helper, `text.py:plural(n, word)`, builds every counted phrase (records, pages, rows, items, fields, Parquet files) in the probe verdict, report, `run`, `data`, `export`, `remove` and `query` output. `page(s)`, `record(s)`, `item(s)` and `field(s)` are gone. `probe.py:_s` was replaced by it.
- **Why:** Requested: "1 records" read as a bug.
- **Alternatives considered:** Fixing only the two lines that were reported (the same mistake would come back in the next message written); a pluralisation library (a dependency for adding an "s").
- **Tradeoff accepted:** Only regular plurals (add "s"); every word used so far is regular.
- **Source:** `made-now`

### 2026-12-04 — An error inside a 200 answer goes in the verdict
- **Decision:** `analyze.py:answer_error` looks at the top-level object, or at the one object of a one-item list. It reports a failure when `status`/`Status` is the text error, fail, failed, failure or false, or when `success`/`ok` is false (any letter case for the names). It adds the first of message, msg, error, error_message, detail, description, reason (cut at 120 characters). The verdict then starts "Reached it, ..." instead of "Works, ..." and its next sentence is "Warning: HTTP said OK, but the answer says Error: <message>". The text is also in `ProbeResult.answer_error` and the JSON output. `ok` stays true: the probe still describes what came back.
- **Why:** Requested. api.postalpincode.in answers 200 with `Status: "Error"` for a pincode that does not exist; "Works" was wrong.
- **Alternatives considered:** Failing the probe (the report with fields is still useful, and `save` would then refuse an API only because one example address had no result); treating a numeric status such as 404 as an error (a numeric `status` is often a domain value, such as an order state); checking only `Status`.
- **Tradeoff accepted:** A numeric `status` field is ignored. An API that names its failure flag something else (`code`, `result`) is not caught. Only the first page is read. `run` does not look at it.
- **Source:** `made-now`

### 2026-12-04 — Records inside a one-item list: use the inner list, and say so
- **Decision:** An answer that is a list of exactly 1 object is an envelope when that object has exactly one non-empty list of objects and its other fields are plain values (or empty), and the objects in the list have more fields than the envelope has other fields. The inner list is then the records, with a Note ("The answer is a list holding 1 object; the records are the N items inside it at 'PostOffice', so that list is used."). The records path is `["0", "PostOffice"]`: a digit step into a list is an index (`analyze.py:dig`; the copy-paste code writes `data[0]["PostOffice"]`). A single object (not in a list) with one list already worked and is unchanged.
- **Why:** Requested for api.postalpincode.in (`[{"Message","Status","PostOffice":[...]}]`): the saved table should hold the post offices, not one row of text and JSON.
- **Alternatives considered:** Always unwrapping a one-item list (turns a real record such as an order with a few line items into its line items); needing 2+ inner items (a pincode with 1 post office would not unwrap); a saved path object `{index: 0, key: ...}` (another format in the TOML, more code in every reader); the index as an integer in the path (every `".".join(path)` would break).
- **Tradeoff accepted:** The field-count rule is a guess. A real record whose child list has more fields than the record has plain fields is unwrapped by mistake, and an envelope with many plain fields is not unwrapped. A real dictionary key made only of digits would be read as an index when the data at that step is a list (not when it is an object). The path "0.PostOffice" shows in `show`/`save` output.
- **Source:** `made-now`

### 2026-12-04 — One key per host (supersedes "user = API name" in Phase 3b)
- **Decision:** The keychain user is the host (`api.data.gov.in`, lowercase, no port), so every saved API on a host reuses one key. Where the key goes (`key_in`, `key_prefix`) stays in each API's saved file, because it is found by searching one API's address. Order of lookup in `keys.py:get(name, host)`: environment variable of the API (`LAKEPULL_KEY_<NAME>`), environment variable of the host (`LAKEPULL_KEY_<HOST>`, dots become `_`), then the keychain. In the keychain an old per-API entry is read first: if the host has no entry, or the same key, it is moved to the host entry and the old one deleted ("migrate on read"); if the host entry holds a different key, the old one is kept and used for that API alone. `key set`, `key test` and `key remove` take a saved API name or a host (a name with a dot that is not a saved API). For a host, `key set` stores the key and lists the APIs that do not know where it goes yet; `key test` uses a saved API of that host; `key remove` deletes the host key (and an old per-API entry). `remove <api>` deletes the host key only when no other saved API uses the host. `run`, `key test` and `save` (after a 401) say "Using your saved key for <host>." when the host's key is used.
- **Why:** Requested: services such as data.gov.in give one key for every dataset at one host, and asking for it again per API is tedious.
- **Alternatives considered:** A "key group" name chosen by the user (one more thing to learn and remember); copying the key into each API's entry (rotating it means changing N entries); matching by registrable domain (needs a public-suffix list; `api.` and `www.` hosts of one company usually take different keys); trying a sibling API's saved place first when saving a second API on the host (fewer requests, but not requested and it adds a rule to the search order).
- **Tradeoff accepted:** Two APIs on one host that need different keys (rare) cannot both use the host entry; the old-entry rule and `LAKEPULL_KEY_<NAME>` keep that case possible but it is not guided. `key remove <api>` removes the key every API on that host uses (the output names them). A second API on the host still searches for where its key goes (up to 9 requests). Subdomains are different hosts. `probe` still does not read stored keys.
- **Source:** `made-now`

### 2026-12-04 — The key-placement search is 9 attempts (record of Phase 3b rule 4, which said 8)
- **Decision:** `keys.CANDIDATES` has 9 places, tried in order, one request each, stop at the first 2xx: header `Authorization: Bearer`, header `X-API-Key`, then query parameters `api_key`, `api-key`, `apikey`, `key`, `appid`, `access_key`, `token`. `keys.MAX_ATTEMPTS = 9` caps it and the output says "attempt N of 9". 400, 401, 403 and 422 mean "not here, try the next place"; any other answer (404, 429, 5xx) stops the search, because it says nothing about the key. If all 9 refuse, the error lists each place with its status and asks for `--key-in`.
- **Why:** The Phase 3b entry listed 8 places; `api-key` was added to the list afterwards (some APIs use the hyphenated name) and the entry was not updated. This entry is the correct record. The count is the most requests a beginner's key will send to a server before lakepull gives up.
- **Alternatives considered:** More places (`x-api-key` in other cases, `Token`/`Basic` schemes, `apiKey`: each is another request against a rate limit and an API that may log failed keys); fewer places (misses common APIs); asking the user where it goes first (the aim is that a beginner does not need to know).
- **Tradeoff accepted:** Up to 9 failing requests with a real key (to the same host), which a strict API could count against the key. Header names are fixed in the list, so a header with another name needs `--key-in`. Authorization always uses `Bearer`.
- **Source:** `made-now`

### 2026-12-04 — 429 in `run`: wait only up to 30 seconds, once; otherwise stop with the time to retry
- **Decision:** (1) `http.make_session` no longer retries 429 and sets `respect_retry_after_header=False`, so urllib3 never sleeps out a `Retry-After` by itself (5xx keep the 3 backoff retries). (2) `engine.py:_get` reads `Retry-After` (seconds or an HTTP date). At 30 seconds or less it waits with a one-line countdown on stderr (`wait_with_countdown`) and sends the request once more. A second 429, a longer wait, or no usable header stops at once with `<API> says you have hit its limit. Try again after <local time> (in about <duration>).` (no header: "It did not say when to try again; wait a few minutes."). A 429 is never retried more than once. (3) The time shows the weekday and date when it is not today.
- **Why:** `run` hung for minutes on NASA `DEMO_KEY` (`Retry-After: 64399`, about 18 hours) because urllib3 slept the whole header. A beginner sees a frozen program, not an error.
- **Alternatives considered:** Capping urllib3's wait (`Retry.DEFAULT_BACKOFF_MAX` does not cap `Retry-After`); a subclass of `Retry` (more code, still hides the wait from the user); retrying 429 several times (rate limits rarely clear in seconds, and each try is another request against a limit already hit).
- **Tradeoff accepted:** `engine.py` now writes the countdown to stderr, the one place it prints (it is progress, and the TUI in Phase 4 can replace `wait_with_countdown`). A 429 with no `Retry-After` is never retried. `probe` and `key test` already stopped on 429 and are unchanged.
- **Source:** `made-now`

### 2026-12-04 — Phase 3b: API keys in the system keychain, found by search, never in a file
- **Decision:** (1) Keys are stored with the `keyring` library (service `lakepull`, user = API name; superseded by "One key per host"). The saved TOML records only `key_in = "header:<Name>"` or `"query:<name>"` (plus `key_prefix = "Bearer "` for Authorization). (2) With no working keychain (checked by a real read, not just the backend's name) nothing is stored: lakepull says so and tells the user to set `LAKEPULL_KEY_<NAME>`. That variable is read first, before the keychain, so it also works as an override. (3) A 401/403 on `save`/`probe` asks for the key with hidden input (`getpass`) when stdin and stderr are terminals; otherwise it explains `--key-env VAR`. `--key-env` takes a variable NAME, never the key (the name is not echoed if it looks like a key). (4) Placement search: Authorization Bearer, X-API-Key, then query `api_key`, `apikey`, `key`, `appid`, `access_key`, `token`; one request each, 8 at most (it is 9: see "The key-placement search is 9 attempts"), stop at the first 2xx. 400/401/403/422 mean "try the next place"; any other answer (404, 429, 5xx) stops the search because it says nothing about the key. `--key-in` skips it. (5) `save`/`probe` first send the request without a key and search only after an auth failure, so a public API never receives the key or gets it recorded. (6) The probe takes the key as a separate `Key` object and adds it at send time (same host only); it is never inside an address string, so reports, `final_url` and snippets cannot hold it. `appid` was added to the secret-name list. (7) `run` redirects: with a key they are followed by hand, same host only. (8) `key set` on an API saved earlier: a single recorded secret name (not Authorization) gives the place with no request; otherwise the search runs. (9) `remove` also deletes the stored key. (10) Error text goes through `redact.scrub` and `mask_url` before it is shown.
- **Why:** Requested: a beginner never has to know where a key goes or keep it in a file. An environment variable beats the keychain so scripts and CI work without a keychain and so the final no-terminal check can run.
- **Alternatives considered:** A `.env` file or a lakepull-owned secrets file (rejected by the requirement: never a plain file); sending the key on the first request (leaks it to APIs that do not need it); a longer search list (more requests to an API that may rate-limit); encrypting a file ourselves (a second place to lose the key, and we would hold the key to it); the key as a URL string in `probe` (every masking path would have to catch it by name).
- **Tradeoff accepted:** Placement names are masked by name, so an unusual query-parameter name given with `--key-in` is protected only because the key is never put in an address we print. Authorization is always sent with `Bearer`; `Basic` or `Token` schemes need another header name or are unsupported. A 200 with an empty list in the wrong place still counts as success. One key per API. The keychain read at `run` can show an unlock prompt on a desktop. Probe cannot store a key (no name), so `probe` asks every time.
- **Source:** `made-now`

### 2026-12-04 — Phase 3a fixes: no value is ever lost, `--all`, size cap, ordered output, `--replace`
- **Decision:** (1) A value that does not fit its column makes that column VARCHAR (`ALTER COLUMN ... SET DATA TYPE VARCHAR`, old values become their text form) and `run` reports "column X changed to text because of value Y"; NULL-on-mismatch is removed. A key column cannot change type (DuckDB refuses on a primary key), so a key value that does not fit stops the run before anything is written. (2) `run` adds new fields to the saved TOML field list and says so; a column changed to text is recorded as VARCHAR there. This reverses "saved field list is not updated by `run`". (3) `run` fetches 5 pages by default (config `default_pages`); `--all` is the only way to fetch every page, prints a warning, and has a 10,000-page safety stop; `--all` and `--pages` exclude each other. Each answer is read with the probe's 5 MB cap (`probe.read_capped`) and a bigger one is an error. (4) `data` and `export` order by `ingested_at`, then the key. (5) `save --replace` re-probes and overwrites the settings after the probe succeeds; without it an existing name is still refused; the table is kept. (6) `show` and `save` describe hash matching in plain words.
- **Why:** Requested. Losing a value silently or by NULL was the worst tradeoff of the previous phase; text keeps everything and the column can still be cast in SQL. The same cap protects memory as in `probe`.
- **Alternatives considered:** Widening to DOUBLE first for int-then-float (more cases, still lossy for strings); a separate saved-fields-vs-table check at `show` time (second source of truth); no ceiling for `--all` (an API that never ends would run forever).
- **Tradeoff accepted:** A column that turned to text stays text. Numbers stored as text sort as text until cast. A bad key value blocks the whole run. `--all` can still be a lot of requests. Ordering by `ingested_at` shows oldest loads first, and a re-run moves rows it updated to the newest time.
- **Source:** `made-now`

### 2026-12-04 — Phase 3a: saved APIs, dynamic columns, one engine layer
- **Decision:** (1) `engine.py` holds all logic as functions returning dataclasses and never printing; `cli.py` parses and prints, Phase 4's TUI will call the same functions. (2) A saved API is `<config dir>/apis/<name>.toml`, written by hand (no TOML-writing dependency), holding no secrets: secret headers and query parameters are dropped and only their names kept under `[auth]`. `run` refuses an API with such names before sending anything. (Keys: see "Phase 3b"; run now uses the stored key.) (3) The table, Parquet folder and report folder are all named after the API. (4) Last run and row count are read from the table (`max(ingested_at)`, `count(*)`), not stored. (5) Columns are decided at run time: an existing table's types win, new columns get BIGINT/DOUBLE/BOOLEAN/VARCHAR from the fetched values; the saved field list is the probe's view when saved and is not updated by `run`. (6) Only columns present in a batch are written, so a missing field never overwrites old data with NULL. (7) New fields: `ALTER TABLE ADD COLUMN` before the upsert, reported. (8) Primary key = top-level `id`, `_id`, `uuid` or `guid`, never empty in the probe sample, text or integer; otherwise a `record_hash` column (SHA-256 of the canonical JSON of the raw record) is the key. For an existing table its own key wins. (9) One level of objects is flattened (`address_city`), deeper values and lists are JSON text; column names are lowercased and cleaned, collisions get `_2`. (10) A fetch error after page 1 keeps the pages already fetched and says so; on page 1 it raises. A repeated page stops paging. (11) `breweries` is a built-in address saved by the normal save logic on first use of `run`/`show`; `data`/`export`/`list` never touch the network for it. The `sources` command and `sources/` package were removed. (12) `query` finds the tables it used with DuckDB's own parser (`json_serialize_sql`), falling back to a word search for non-SELECT statements. (13) `remove` asks before deleting data and treats no answer as "no"; it never deletes exported files. `export` refuses to overwrite a path the user named. (14) Names must start with a letter.
- **Why:** Requested: every report, table and query belongs to a named API; Phase 4 needs a UI-independent layer. The no-secrets rule and refusing to run keyed APIs avoid a half-working state until Phase 3b. Run-time types and "present columns only" keep existing data intact (the old breweries table, with DOUBLE longitude, loads strings like "1.5" into it). A hash key is the only way to de-duplicate APIs like catfact.ninja and pokeapi that have no id. Starting with a letter keeps names usable as unquoted SQL table names.
- **Alternatives considered:** A TOML library for writing (a new dependency for flat data); storing run stats in the settings file or a runs table (second source of truth to keep in sync); trusting probe types at run time (a later page with a string in an integer column would lose data; run-time inference with a report is safer); widening column types automatically (needs `ALTER COLUMN TYPE`, awkward on a table with a primary key); regex only to find tables in a query (matches words inside strings and column names); refusing a built-in's offline use (breaks "existing data keeps working"); `--force` for `save` (not requested; `remove` then `save` does it).
- **Tradeoff accepted:** (Superseded by "Phase 3a fixes": a value that does not fit now turns the column to text.) Column-name collisions are numbered by order of appearance, which can differ between records. The saved field list can go stale. Rows come back in no guaranteed order from `data` and `export`. The response body of `run` has no size cap (probe has one). An API whose `id` is not unique in practice loses rows to "last wins" (warned). `save` of a name that exists is refused.
- **Source:** `made-now`

### 2026-12-04 — Record list: prefer known names, skip pagination links
- **Decision:** `analyze.find_records` ranks candidate lists: not link-like first, then known record names (data, results, items...), then largest. Link-like = under `links/pagination/meta/...` or objects with only url/href/label/active/page/rel/title fields. A note names all lists found and the one used.
- **Why:** catfact.ninja (Laravel) has `links` as long as `data`; "largest list wins" picked the links.
- **Alternatives considered:** only a name blocklist (misses renamed link arrays); only name preference (fails when records are under an unknown key and links exist).
- **Tradeoff accepted:** a real record list that only has url+label fields is skipped if another list exists.
- **Source:** `made-now`

### 2026-12-04 — Probe fixes: 20 s timeout with one retry, new exit codes, rate limit and "Slow" in the verdict
- **Decision:** Probe timeout is a fixed 20 s (`probe.TIMEOUT`), no longer the config `timeout`. A timed-out request is sent once more; that one retry is allowed on top of the pages+1 budget and is recorded (`retried`). Responses over 3 s get "Slow: took X s." in place of the "Answered in" sentence. Exit codes: 0 = a report was made (any HTTP status, empty list, non-JSON); 1 = could not probe (DNS, connection refused, SSL, invalid URL, timeout after retry); 2 = wrong usage (`UsageError`, argparse). The verdict names the limit from rate-limit headers; the period is exact only from a `RateLimit-Policy` `w=`, otherwise it is guessed from the reset time and worded "probably per hour".
- **Why:** Requested. Slow free APIs (a real 10 s timeout happened in testing) should not look dead. Exit 0 for a 401 or 404 means scripts can tell "the API said no" from "nothing could be reached".
- **Alternatives considered:** Keep the config timeout (the saved file said 10 and would override); retry on any error (more requests, hides real failures); say "per hour" without "probably" (a lie when only the reset time is known).
- **Tradeoff accepted:** `run` still uses the config timeout, probe ignores it. A timeout costs up to 40 s. The retry breaks the strict pages+1 request cap by one. Exit 0 no longer means the API works; the verdict and `outcome` do.
- **Source:** `made-now`

### 2026-12-04 — Pagination names `_page`, `_limit`, `_start`, `page_size`, `pageSize`, `size`, `skip`, `take`, `start`; size-only hints
- **Decision:** These names are recognised in the address and as step sizes. A size parameter alone implies a style to try: `_limit` -> `_page` then `_start`; `take` -> `skip`; `size`/`pageSize`/`page_size` -> `page`. Everything is still only "confirmed" after page 2 is fetched and differs.
- **Why:** json-server style APIs (jsonplaceholder) and .NET/Java style APIs use these names; "no pagination" was wrong for addresses that already used them.
- **Alternatives considered:** Guess every name on every probe (blows the request budget).
- **Tradeoff accepted:** An API with these parameters that the user did not put in the address is still found only through plain `page`/`offset` guesses.
- **Source:** `made-now`

### 2026-12-04 — Secrets are also masked by value shape (supersedes "by name only")
- **Decision:** Besides the name rule, a header or query value is hidden when it starts with `sk_`, `pk_`, `rk_`, `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`, `github_pat_`, `xox?-`, `AKIA`+8, `Bearer `/`Basic `, or is one run of 32+ letters/digits/`_+/=` containing both a letter and a digit. Hyphens are excluded so UUIDs stay readable. The value rule is not applied to response field samples (ids there are not secrets). Error text for a bad `--header` never echoes the item if it looks secret.
- **Why:** Requested: people paste keys under any name.
- **Alternatives considered:** Masking every long value (hides UUIDs and ids); entropy scoring (unpredictable).
- **Tradeoff accepted:** Keys with hyphens or under 32 characters and no known prefix still show under a harmless name. A 32-char hex checksum in a URL parameter is masked.
- **Source:** `made-now`

### 2026-12-04 — `probe` reads JSON only, looks at one URL, and uses a plain-data result object
- **Decision:** `probe.probe()` returns one `ProbeResult` dataclass (plain types, secrets already masked). `report.py` renders it three ways (terminal text, Markdown file, JSON); no renderer touches the network. REST + JSON only; HTML, XML, CSV and the like produce a "not supported yet" style message.
- **Why:** Phase 4 (a web UI) must reuse the same result. Keeping rendering out of the probe makes that a new renderer, not a rewrite. Beginners mostly pass JSON APIs.
- **Alternatives considered:** Printing straight from the probe (not reusable); raising exceptions for 401/404/timeouts (the report with its advice is the useful output, so the probe only raises for bad input like a malformed URL or header).
- **Tradeoff accepted:** Terminal and Markdown share one content builder, so they cannot differ much in structure. Exit code is 1 for anything that is not a working JSON answer, including 401 (the report was still produced).
- **Source:** `made-now`

### 2026-12-04 — Request budget of pages+1, no retries, manual redirects
- **Decision:** One `_Client` allows at most `pages + 1` requests in total, redirect hops included. Retries are off (`make_session(0)`). Redirects are followed by hand (max 3) and the user's `--header` values are sent only to the original host. Bodies are read in chunks and cut at 5 MB. 429 ends the probe at once. The lakepull User-Agent cannot be overridden by `--header`.
- **Why:** "Polite to APIs" is a stated requirement; a hidden retry or redirect is an extra request. `requests` would forward a custom key header like `X-API-Key` to another host on redirect, which leaks it. The 5 MB cap protects the low-RAM laptop and the API.
- **Alternatives considered:** `requests` automatic redirects (leaks custom headers, uncounted requests); retry on 5xx (breaks the request promise).
- **Tradeoff accepted:** A flaky API shows an error instead of being retried. The timeout is per read, not for the whole download. A redirect on page 1 uses part of the budget, leaving fewer pagination guesses.
- **Source:** `made-now`

### 2026-12-04 — Pagination: follow what the API offers, else guess `page` then `offset`; label "confirmed" or "guessed"
- **Decision:** Hints are tried in this order: Link header, next-link or cursor keys in the body, page/offset parameters already in the address, then plain guesses (`page=2`, then `offset=<records on page 1>`). A style is "confirmed" only when the page it points to was fetched and held a record not seen before. Anything else is "guessed". Single objects get no guessing.
- **Why:** An honest label matters more than a confident one: many APIs ignore unknown parameters and return the same page, which would look like paging if only the status was checked.
- **Alternatives considered:** Only reading docs-like hints (misses APIs that page silently); guessing many parameter names such as `_page`, `skip`, `start` (more requests than the budget allows).
- **Tradeoff accepted:** APIs that use other names (e.g. json-server's `_page`) are reported as "no sign of pagination". A cursor token's parameter name is a guess from the key name.
- **Source:** `made-now`

### 2026-12-04 — Secrets are masked by name (extended by value shape, see above), and code snippets read them from environment variables
- **Decision:** Header and query-parameter names matching `authorization|cookie|key|token|secret|passw|credential|signature` are masked as `***` in every output. Snippets use `os.environ[...]`, `process.env[...]` or `$NAME`, named after the header or parameter. Sample values in the field table are masked only for narrow secret-looking field names, and nested objects are never dumped.
- **Why:** Reports get saved and shared; a beginner should not paste a key into a file by accident.
- **Alternatives considered:** Masking by value shape (false negatives and positives); one fixed variable name (confusing with several secrets).
- **Tradeoff accepted:** A secret in a harmlessly named header would show. Broad name matching also hides harmless values like `X-Request-Key`.
- **Source:** `made-now`

### 2026-12-04 — Probe sends an `Origin` header to test CORS
- **Decision:** Every probe request carries `Origin: https://lakepull.example` and `Accept: application/json`. CORS is "allowed" when `Access-Control-Allow-Origin` is `*` or that origin.
- **Why:** Many servers only send CORS headers when the request names an origin; without it the answer would be a false "no".
- **Alternatives considered:** No Origin header (false negatives); a real preflight `OPTIONS` request (an extra request per probe).
- **Tradeoff accepted:** Only a simple GET is judged. Custom headers such as a key need a preflight that is not checked.
- **Source:** `made-now`

### 2026-12-04 — Term explanations live in `terms.json`; the report includes the ones it uses by scanning its own text
- **Decision:** `lakepull/terms.json` holds `{term, pattern, meaning}`. `terms.used_in(text)` returns the terms whose pattern matches the verdict and details text.
- **Why:** The web UI can load the same file. Scanning the text avoids keeping a separate list of "terms used" in sync with the wording.
- **Alternatives considered:** Terms tracked by flags set in the probe (drifts when wording changes); Python dict (not reusable from a UI).
- **Tradeoff accepted:** A pattern can match in a way that is not about the term (e.g. the word "key"); a harmless extra line.
- **Source:** `made-now`

### 2026-12-04 — `run` and `query` create the config on first use (supersedes the "missing config is an error" part of the strict-config decision)
- **Decision:** `config.load_or_init()` writes the default config and creates the data folder when the config file does not exist. Bad or unreadable configs are still errors. `probe` uses it too, to find the folder for `reports/`.
- **Why:** Requested: beginners should not hit "run init first". `init` stays for people who want to see or edit the file first.
- **Alternatives considered:** Probe with no config and no saved report (loses the saved Markdown); keep failing (the old behaviour).
- **Tradeoff accepted:** A first `query` now creates files before saying "no database yet". A broken config also stops `probe`.
- **Source:** `made-now`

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

### 2026-12-03 — Config is strict: missing, malformed or unknown keys are errors (`~` handling updated; missing-file part superseded by "`run` and `query` create the config on first use")
- **Decision:** `config.toml` is read with `tomllib`. A missing file says "run `lakepull init`". Bad TOML, wrong types, out-of-range values, unknown keys and a relative `data_dir` raise `LakepullError`. `init` never overwrites an existing file. A leading `~` in `data_dir` is expanded with `Path.expanduser()` before the absolute-path check (changed later the same day; the first version rejected `~`).
- **Why:** The audit found config errors silently replaced by defaults, which put data in the wrong place. No relative paths was a stated requirement.
- **Alternatives considered:** Defaults when the file is missing (what the old code did).
- **Tradeoff accepted:** `run` and `query` fail until the user has run `init`. `sources` and `init` work without a config.
- **Source:** `made-now`

### 2026-12-03 — No pandas, no pyarrow: plain tuples and DuckDB for Parquet (still true; per-column types now come from the table or the fetched values)
- **Decision:** Records become tuples in schema order. Each column's `sql_type` drives coercion (`DOUBLE` to float, others to stripped text). DuckDB writes Parquet.
- **Why:** The old code needed pandas and pyarrow only to carry rows between steps. Dropping both removes two large dependencies and the memory they cost.
- **Alternatives considered:** Keep pandas DataFrames (the old design; heavy for a CLI installed with pipx).
- **Tradeoff accepted:** No DataFrame conveniences in transform. New column types need a branch in `schema.coerce`.
- **Source:** `made-now`

### 2026-12-03 — Source layout: one module per source, dict registry, no base class (Superseded by "Phase 3a: saved APIs, dynamic columns, one engine layer")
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
