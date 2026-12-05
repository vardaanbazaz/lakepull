"""All lakepull logic. Plain functions that return data and never print: the CLI (and later the TUI) call these.

Every error is a `LakepullError` that names the API and says what to do next.
"""

import json
import math
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import duckdb
import requests

from lakepull import apis, http, keys, load, paginate, probe, report, schema, transform
from lakepull.analyze import dig
from lakepull.apis import SavedApi, check_name
from lakepull.config import Config
from lakepull.errors import LakepullError
from lakepull.redact import is_secret, mask_url, scrub, split_secret_params
from lakepull.text import plural

# Created on first use by the same logic as `lakepull save`.
BUILTIN = {"breweries": "https://api.openbrewerydb.org/v1/breweries"}
KEY_NAMES = ("id", "_id", "uuid", "guid")
MAX_QUERY_ROWS = 1000
OVERLAP_SHARE = 0.10  # repeats above this share of the fetched records get a note
MAX_ALL_PAGES = 10_000  # safety stop for --all
EXPORT_FORMATS = {"csv": "(FORMAT CSV, HEADER)", "json": "(FORMAT JSON, ARRAY true)", "parquet": "(FORMAT PARQUET)"}


class NotSaved(LakepullError):
    """`save` stopped without writing anything. `.probe` holds what the probe found."""

    def __init__(self, message: str, result: probe.ProbeResult):
        super().__init__(message)
        self.probe = result


# ---------- save ----------


@dataclass
class SaveResult:
    api: SavedApi
    probe: probe.ProbeResult
    path: Path
    report_path: Path
    removed_secrets: list[str]  # names of secret parameters/headers that were NOT saved
    stored: keys.Stored | None = None  # where the key went, when one was given
    notes: list[str] = field(default_factory=list)  # things the user must know (a --replace change that cannot reach existing columns)


def _sql_type(probe_type: str) -> str:
    kinds = set(probe_type.split("/")) - {"null"}
    if kinds == {"integer"}:
        return "BIGINT"
    if kinds and kinds <= {"integer", "number"}:
        return "DOUBLE"
    if kinds == {"boolean"}:
        return "BOOLEAN"
    return "VARCHAR"


def columns_from_probe(fields: list[dict]) -> list[dict]:
    """Probe fields -> the columns `run` will make: one level of objects flattened, the rest JSON text."""
    names = {f["name"] for f in fields}
    out: list[dict] = []
    taken: set[str] = set()
    for f in fields:
        parts = f["name"].split(".")
        if len(parts) > 2 or (len(parts) == 1 and f["type"] == "object" and any(n.startswith(f["name"] + ".") for n in names)):
            continue  # inside a JSON column / replaced by its child columns
        col = transform.unique_name("_".join(parts), taken)
        taken.add(col)
        out.append({"name": col, "type": _sql_type(f["type"])})
    return out


def _pick_key(fields: list[dict]) -> str | None:
    """An `id`-like top-level field that is never empty in the sample and is text or whole numbers."""
    top = {f["name"]: f for f in fields if "." not in f["name"]}
    for cand in KEY_NAMES:
        f = top.get(cand)
        if f and f["empty_count"] == 0 and f["type"] in ("integer", "string"):
            return schema.sanitize_name(cand)
    return None


def _check_match(name: str, match: list[str], fields: list[dict]) -> list[str]:
    """The --match names as column names; an error naming the real columns when one is not a column of this API."""
    have = [f["name"] for f in fields]
    out = []
    for m in match:
        col = m if m in have else schema.sanitize_name(m)
        if col not in have:
            raise LakepullError(f"API {name!r}: --match field {m!r} is not a field of this API. Its fields are: {', '.join(have)}.")
        if col in out:
            raise LakepullError(f"API {name!r}: --match field {m!r} is named twice.")
        out.append(col)
    return out


def save_api(cfg: Config, name: str, url: str, headers: list[tuple[str, str]] = (), pages: int = 2, probe_fn=probe.probe, replace: bool = False, key: keys.Key | None = None, match: list[str] | None = None, dates: str = "", place: keys.Placement | None = None) -> SaveResult:
    check_name(name)
    old_dates = apis.load(name).dates if replace and apis.exists(name) else ""
    if apis.exists(name) and not replace:
        raise LakepullError(
            f"API {name!r} is already saved ({apis.api_file(name)}). "
            f"To probe again and replace its settings (the table is kept) add --replace, or pick another name."
        )
    url = url.strip()
    if "@" in urlsplit(url).netloc:
        raise LakepullError(f"API {name!r}: the address contains a username or password, which lakepull never stores. Remove it from the address.")
    headers = list(headers)
    clean_url, secret_params = split_secret_params(url)
    result = probe_fn(url, headers, pages, **({"key": key} if key else {}))
    if not result.ok:
        raise NotSaved(f"Nothing saved for API {name!r}. {result.verdict}", result)
    if result.records["kind"] != "list" or not result.fields:
        raise NotSaved(
            f"Nothing saved for API {name!r}: this address returns {result.records['kind']}, not a list of records "
            f"with fields. Look in the API's documentation for the address that lists the items, then try again.",
            result,
        )
    secret_headers = [n for n, v in headers if is_secret(n, v)]
    fields = columns_from_probe(result.fields)
    match = _check_match(name, match, fields) if match else []
    if match and (info := load.inspect(cfg.db_path, name)) and set(info.keys) != set(match):
        raise _match_conflict(name, info, match)
    pag = result.pagination
    api = SavedApi(
        name=name,
        url=clean_url,
        saved_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        records_path=list(result.records["path"]),
        headers={n: v for n, v in headers if not is_secret(n, v)},
        pagination={k: pag.get(k) for k in ("style", "confidence", "via", "param", "next_key", "next_is_url")},
        fields=fields,
        primary_key=None if match else _pick_key(result.fields),
        match=match,
        dates=dates,
        auth={"needed": result.auth.get("needed", "no"), "header_names": secret_headers, "query_params": secret_params},
    )
    if key or place:  # `place`: the TUI already found where the key goes (and stored it) while probing this address
        where = key.placement if key else place
        api.auth.update(needed="yes", key_in=where.text, key_prefix=where.prefix)
    notes = _replace_notes(cfg, api, old_dates) if replace else []
    path = apis.write(api)
    report_path = report.save_markdown(cfg.data_dir, result, subdir=name)
    return SaveResult(api, result, path, report_path, [*secret_headers, *secret_params], keys.store(keys.host_of(clean_url), key.value) if key else None, notes)


def _rebuild_command(api: SavedApi) -> str:
    parts = [f"lakepull save {api.name} {shlex.quote(api.url)}"]
    parts += [f"--header {shlex.quote(f'{k}: {v}')}" for k, v in api.headers.items()]
    if api.auth.get("key_in"):
        parts.append(f"--key-in {api.auth['key_in']}")
    if api.match:
        parts.append(f"--match {','.join(api.match)}")
    if api.dates:
        parts.append(f"--dates {api.dates}")
    return " ".join(parts)


def _replace_notes(cfg: Config, api: SavedApi, old_dates: str) -> list[str]:
    """After `save --replace`: what the new settings cannot change in a table that already exists."""
    if api.dates == old_dates or load.inspect(cfg.db_path, api.name) is None:
        return []
    new = api.dates or "(not set)"
    return [
        f"--dates {new} is saved, but the table {api.name!r} already exists and its columns keep the types they have: a date column already stored as text stays text, "
        f"and a column that is part of the key cannot change type at all. Only columns the table does not have yet are read with the new setting. "
        f"To rebuild the table with the new setting, delete it and load it again (this deletes the table's data, its Parquet files and its reports; `remove` asks first):\n"
        f"    lakepull remove {api.name}\n    {_rebuild_command(api)}\n    lakepull run {api.name}"
    ]


def _match_conflict(name: str, info: load.TableInfo, match: list[str]) -> LakepullError:
    now = "a hash of the whole record" if info.keys == (schema.HASH_COLUMN,) else ", ".join(info.keys) or "nothing"
    return LakepullError(
        f"API {name!r}: its table is matched on {now}, and a table's matching cannot be changed after it exists, so --match {','.join(match)} would not work. "
        f"Run `lakepull remove {name}` (it asks before deleting the data) and save again, or save under another name."
    )


def get_api(cfg: Config, name: str, notes: list[str] | None = None, probe_fn=probe.probe) -> SavedApi:
    """Load a saved API; the built-in example is saved first if this is its first use."""
    check_name(name)
    if not apis.exists(name) and name in BUILTIN:
        try:
            save_api(cfg, name, BUILTIN[name], probe_fn=probe_fn)
        except LakepullError as err:
            raise LakepullError(
                f"API {name!r} is a built-in example that is saved on first use, and that failed: {err} "
                "Check your internet connection, then run the command again."
            ) from err
        if notes is not None:
            notes.append(f"Saved the built-in example API {name!r} ({BUILTIN[name]}).")
    return apis.load(name)


def unsaved_builtins() -> list[str]:
    return [n for n in BUILTIN if not apis.exists(n)]


# ---------- run ----------


@dataclass
class RunResult:
    name: str
    pages: int
    fetched: int
    new: int = 0
    updated: int = 0
    parquet: Path | None = None
    key: str = ""  # the column rows are matched on (the --match columns joined by ", ")
    keys: list[str] = field(default_factory=list)
    key_is_hash: bool = False
    added_columns: list[str] = field(default_factory=list)
    dropped_no_key: int = 0
    not_objects: int = 0
    duplicates: int = 0
    widened: dict = field(default_factory=dict)  # column -> (old type, value): changed to text
    made_double: dict = field(default_factory=dict)  # column -> decimal value: a whole-number column changed to DOUBLE
    new_fields: list[str] = field(default_factory=list)  # added to the saved field list
    notes: list[str] = field(default_factory=list)


def _fail(api: SavedApi, what: str, nxt: str) -> LakepullError:
    return LakepullError(f"API {api.name!r}: {what} {nxt}")


MAX_REDIRECTS = 3
MAX_WAIT = 30  # seconds of Retry-After lakepull will sit through; longer than this it stops


def _retry_seconds(value: str | None) -> int | None:
    """Retry-After as whole seconds (a number, or a date). None when missing or unreadable."""
    value = (value or "").strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, math.ceil((when - datetime.now(timezone.utc)).total_seconds()))


def _duration(secs: int) -> str:
    if secs < 60:
        return f"{secs} second{'s' * (secs != 1)}"
    mins = round(secs / 60)
    if mins < 60:
        return f"{mins} minute{'s' * (mins != 1)}"
    hours, mins = divmod(mins, 60)
    if hours >= 10:  # minutes no longer matter
        hours += mins >= 30
        mins = 0
    return f"{hours} hour{'s' * (hours != 1)}" + (f" {mins} minute{'s' * (mins != 1)}" if mins else "")


def limit_message(name: str, secs: int | None) -> str:
    if secs is None:
        return f"{name} says you have hit its limit. It did not say when to try again; wait a few minutes."
    at = datetime.now().astimezone() + timedelta(seconds=secs)
    shown = at.strftime("%H:%M") if at.date() == datetime.now().astimezone().date() else at.strftime("%a %d %b %H:%M")
    return f"{name} says you have hit its limit. Try again after {shown} (in about {_duration(secs)})."


def wait_with_countdown(secs: int, name: str) -> None:
    """Sit out a short Retry-After, with one line on stderr counting down."""
    try:
        for left in range(secs, 0, -1):
            sys.stderr.write(f"\r{name}: hit the API's limit, trying again in {left}s ")
            sys.stderr.flush()
            time.sleep(1)
    finally:
        sys.stderr.write("\r" + " " * (len(name) + 50) + "\r")
        sys.stderr.flush()


def _get(session, api: SavedApi, url: str, timeout: float, key: keys.Key | None = None, retried: bool = False, quiet: bool = False):
    base = {"Accept": "application/json", **{k: v for k, v in api.headers.items() if k.lower() != "user-agent"}}
    secret = key.value if key else None
    shown = lambda u: scrub(mask_url(u), secret)  # noqa: E731 - never put a key in a message
    host = urlsplit(url).netloc
    try:
        for _ in range(MAX_REDIRECTS + 1):
            headers, send = keys.apply(key, base, url)
            # With a key, redirects are followed by hand so the key never leaves its website.
            with session.get(send, headers=headers, timeout=timeout, stream=True, allow_redirects=not key) as resp:
                body, cut = probe.read_capped(resp)
                s, links, retry_after, location = resp.status_code, resp.links, resp.headers.get("Retry-After"), resp.headers.get("Location")
            if not (key and 300 <= s < 400 and location):
                break
            url = urljoin(url, location)
            if urlsplit(url).netloc != host:
                raise _fail(api, "the server redirected to another website.", "lakepull does not send your key there. Check the address in `lakepull show " + api.name + "`.")
    except requests.RequestException as err:
        kind = http.classify(err)
        nxt = {"timeout": "It may be slow or down: try again in a minute.", "dropped": "Try again in a minute; the server may be overloaded or turning away programs."}.get(kind, "Check your internet connection and the address in `lakepull show " + api.name + "`, then run again.")
        raise _fail(api, scrub("the request failed: " + http.net_words(err, urlsplit(url).hostname or host), secret), nxt) from None
    url = shown(url)
    if s in (401, 403) or (s == 400 and keys.answer_wants_key(body)):
        if key:
            raise _fail(api, f"the server refused the key ({s}) at {url}.", f"It may be wrong, expired or revoked. Run `lakepull key test {api.name}`, then `lakepull key set {api.name}` to replace it.")
        raise _fail(api, f"the server refused access ({s}) at {url}.", f"It probably needs a key: run `lakepull key set {api.name}`. Or it blocks this client; `lakepull probe` on the address shows what it says.")
    if s == 404:
        raise _fail(api, f"nothing found (404) at {url}.", f"The API may have moved. Check its documentation, then save it again with `lakepull save {api.name} <new url> --replace`.")
    if s == 429:
        secs = _retry_seconds(retry_after)
        if retried or secs is None or secs > MAX_WAIT:  # a 429 is retried once, and only after a short wait
            raise LakepullError(limit_message(api.name, secs))
        time.sleep(secs) if quiet else wait_with_countdown(secs, api.name)  # quiet: the full-screen app owns the terminal, stderr text would break it
        return _get(session, api, url, timeout, key, retried=True, quiet=quiet)
    if not 200 <= s < 300:
        raise _fail(api, f"the server answered HTTP {s} for {url} (after retries).", "Wait a few minutes and run again. If it keeps failing, check the API's status page.")
    if cut:
        raise _fail(api, f"the answer from {url} is larger than {probe.MAX_BYTES // 1_000_000} MB, so lakepull stopped reading it to protect your memory.", "Ask for less: look in the API's documentation for a limit or per_page option, add it to the address (for example ?limit=20), and save again with --replace.")
    try:
        return json.loads(body.decode("utf-8-sig")), links
    except (ValueError, UnicodeDecodeError) as err:
        raise _fail(api, f"the answer from {url} is not valid JSON.", f"The API may have changed. Run `lakepull probe {url}` to see what it returns.") from err


def fetch_records(cfg: Config, api: SavedApi, pages: int, notes: list[str], key: keys.Key | None = None, quiet: bool = False) -> tuple[list, int]:
    """Follow the saved pagination for up to `pages` pages. Returns (records, pages fetched)."""
    session = http.make_session(cfg.max_retries)
    p = api.pagination
    hint = {"style": p.get("style", "none"), "via": p.get("via"), "param": p.get("param"), "next_key": p.get("next_key"), "next_is_url": bool(p.get("next_is_url"))}
    records: list = []
    n, url = 0, api.url
    while True:
        try:
            data, links = _get(session, api, url, cfg.timeout, key, quiet=quiet)
        except LakepullError as err:
            if n == 0:
                raise
            notes.append(f"Stopped after page {n}: {err} The {plural(n, 'page')} fetched were still saved; run again to retry.")
            break
        recs = dig(data, api.records_path) if api.records_path else data
        if not isinstance(recs, list):
            if n == 0:
                where = f"at {'.'.join(api.records_path)!r}" if api.records_path else "at the top level"
                raise _fail(api, f"expected a list of records {where}, but the answer holds {type(recs).__name__}.", f"The API may have changed. Run `lakepull probe {api.url}` to see what it returns now.")
            notes.append(f"Stopped after page {n}: page {n + 1} did not hold a list of records.")
            break
        if not recs:
            if n == 0:
                notes.append("The API returned an empty list, so there was nothing to load.")
            break
        if n and not paginate.differs(records, recs):
            notes.append(f"Stopped after page {n}: page {n + 1} held nothing new (the API may ignore its paging parameter).")
            break
        records.extend(recs)
        n += 1
        if n >= pages or hint["style"] == "none":
            if n >= MAX_ALL_PAGES:
                notes.append(f"Stopped at the safety limit of {MAX_ALL_PAGES} pages.")
            break
        nxt = paginate.next_url(hint, url, links, data, len(recs))
        if nxt is None:
            break
        url = nxt
    return records, n


def _stored_key(api: SavedApi, notes: list[str] | None = None) -> keys.Key | None:
    """The key `run` sends, or None for an API that needs none. Raises when it needs one that is not here."""
    place = api.key_placement
    if place is None and not api.secret_names:
        return None
    env = keys.env_var(api.name)
    found = keys.get(api.name, keys.host_of(api.url))
    if found is None:
        b = keys.backend()
        why = "" if b.usable else f" (no system keychain works here: {b.problem})"
        raise _fail(api, f"it needs a key, and none is stored for it{why}.", f"Run `lakepull key set {api.name}` to enter it, or set the environment variable {env}.")
    if place is None:
        raise _fail(api, f"lakepull has a key for it but does not know where the key goes ({', '.join(api.secret_names)} was named when it was saved).", f"Run `lakepull key set {api.name}` again: it finds the right place.")
    if notes is not None and found.reuse_note:
        notes.append(found.reuse_note)
    return keys.Key(place, found.value, env)


def run_api(cfg: Config, name: str, pages: int | None = None, probe_fn=probe.probe, all_pages: bool = False, quiet: bool = False) -> RunResult:
    notes: list[str] = []
    api = get_api(cfg, name, notes, probe_fn)
    key = _stored_key(api, notes)
    pages = MAX_ALL_PAGES if all_pages else pages if pages is not None else cfg.default_pages
    records, n_pages = fetch_records(cfg, api, pages, notes, key, quiet)
    result = RunResult(name, n_pages, len(records), notes=notes)
    if not records:
        return result

    try:
        info = load.inspect(cfg.db_path, name)
        if info and not info.keys:
            raise _fail(api, f"the table {name!r} in the database has no primary key, so lakepull cannot update it.", f"Rename or drop that table (`lakepull remove {name}` asks before deleting), then run again.")
        if info and api.match and set(info.keys) != set(api.match):
            raise _match_conflict(name, info, api.match)
        key = list(info.keys) if info else api.match or ([api.primary_key] if api.primary_key else [])
        if key == [schema.HASH_COLUMN]:
            key = []
        try:
            t = transform.transform(records, key, info.columns if info else {}, api.dates)
        except LakepullError as err:
            raise _fail(api, f"{err}. Nothing was written.", f"Check the API's documentation for what its key field holds, then save it again with `lakepull save {name} <url> --replace`.") from err
        result.keys = [c.name for c in t.columns if c.primary_key]
        result.key, result.key_is_hash = ", ".join(result.keys), not key
        result.notes.extend(t.notes)
        if api.pagination.get("style") == "offset" and n_pages > 1 and t.duplicates > OVERLAP_SHARE * len(records):
            result.notes.append(
                f"{plural(t.duplicates, 'record')} of {len(records)} fetched ({t.duplicates / len(records):.0%}) repeated one from an earlier page. "
                "The data probably changed while lakepull was paging, so some records may also have been missed. "
                "Use a bigger page size in the URL (for example limit=500) if the API allows it, so fewer pages are needed."
            )
        result.added_columns = [c.name for c in t.columns if info and c.name not in info.columns]
        result.dropped_no_key, result.not_objects = t.dropped_no_key, t.not_objects
        result.duplicates, result.widened, result.made_double = t.duplicates, t.widened, t.made_double
        if not t.rows:
            raise _fail(api, f"none of the {plural(len(records), 'fetched record')} had a usable {result.key!r} value, so nothing was written.", f"The API may have changed. Run `lakepull probe {api.url}` and save it again.")
        loaded = load.upsert(cfg.db_path, cfg.lake_dir, name, name, t.columns, t.rows)
    except duckdb.Error as err:
        raise _fail(api, f"could not write to the database ({err}).", "If another lakepull command is running, wait for it to finish and run again.") from err
    result.new, result.updated, result.parquet = loaded
    _update_fields(api, t.columns, result)
    return result


def _update_fields(api: SavedApi, columns, result: RunResult) -> None:
    """Keep the saved field list in step with the table: add new fields, record columns changed to text."""
    have = {f["name"]: f for f in api.fields}
    changed = False
    for c in columns:
        if c.name in schema.RESERVED:
            continue
        if c.name not in have:
            api.fields.append({"name": c.name, "type": c.sql_type})
            result.new_fields.append(c.name)
            changed = True
        elif have[c.name]["type"] != c.sql_type:  # the table's real type: a text column that became TIMESTAMP, or a number that became text
            have[c.name]["type"] = c.sql_type
            changed = True
    if changed:
        apis.write(api)


# ---------- list / show ----------


@dataclass
class ApiSummary:
    name: str
    url: str
    last_run: datetime | None  # newest ingested_at in its table
    rows: int | None  # None: never run


def list_apis(cfg: Config) -> list[ApiSummary]:
    out = []
    con = None
    try:
        if cfg.db_path.is_file():
            con = duckdb.connect(str(cfg.db_path), read_only=True)
        for name in apis.names():
            api = apis.load(name)
            rows = last = None
            if con:
                try:
                    rows, last = con.execute(f"SELECT count(*), max(ingested_at) FROM {schema.ident(name)}").fetchone()
                except duckdb.CatalogException:
                    pass
            out.append(ApiSummary(name, api.url, last, rows))
    except duckdb.Error as err:
        raise LakepullError(f"could not read the database ({err}). If another lakepull command is running, wait for it to finish and try again.") from err
    finally:
        if con:
            con.close()
    return out


def latest_report(cfg: Config, name: str) -> Path | None:
    folder = cfg.data_dir / "reports" / check_name(name)
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    return files[-1] if files else None


@dataclass
class ShowResult:
    api: SavedApi
    path: Path
    report_path: Path | None
    notes: list[str]
    key_source: str | None = None  # where the key is kept, None when it is not found
    types: dict = field(default_factory=dict)  # column -> real type in the table; empty when there is no table yet


def show_api(cfg: Config, name: str, probe_fn=probe.probe) -> ShowResult:
    notes: list[str] = []
    api = get_api(cfg, name, notes, probe_fn)
    found = keys.get(name, keys.host_of(api.url))
    info = load.inspect(cfg.db_path, name)
    return ShowResult(api, apis.api_file(name), latest_report(cfg, name), notes, found.source if found else None, info.columns if info else {})


# ---------- data / query / export ----------


def _require_table(cfg: Config, name: str) -> load.TableInfo:
    check_name(name)
    if not apis.exists(name) and name not in BUILTIN:
        apis.load(name)  # raises: no saved API named ...
    info = load.inspect(cfg.db_path, name)
    if info is None:
        raise LakepullError(f"API {name!r} has no data yet. Run `lakepull run {name}` first.")
    return info


@dataclass
class Rows:
    columns: list[str]
    rows: list[tuple]
    total: int | None = None  # rows in the table (data) or None
    truncated: bool = False
    hidden: list[str] = field(default_factory=list)  # columns left out of `columns` on purpose


def _order_by(info: load.TableInfo) -> str:
    """Oldest load first, then by key: the same order every time."""
    cols = [c for c in ("ingested_at", *info.keys) if c in info.columns]
    return " ORDER BY " + ", ".join(schema.ident(c) for c in cols) if cols else ""


def get_rows(cfg: Config, name: str, limit: int = 10, all_columns: bool = False) -> Rows:
    """The first rows of a table. `record_hash` (lakepull's own bookkeeping column) is left out unless `all_columns`."""
    info = _require_table(cfg, name)
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        tbl = schema.ident(name)
        hide = not all_columns and schema.HASH_COLUMN in info.columns
        cur = con.execute(f"SELECT *{f' EXCLUDE ({schema.ident(schema.HASH_COLUMN)})' if hide else ''} FROM {tbl}{_order_by(info)} LIMIT ?", [limit])
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        total = con.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0]
    except duckdb.Error as err:
        raise LakepullError(f"API {name!r}: could not read its table ({err}).") from err
    finally:
        con.close()
    return Rows(cols, rows, total, hidden=[schema.HASH_COLUMN] if hide else [])


@dataclass
class QueryResult(Rows):
    tables: list[str] = field(default_factory=list)


def _tables_used(con, sql: str, known: set[str]) -> list[str]:
    """Tables a query reads. Uses DuckDB's own parser for SELECTs, a word search for other statements."""
    found: set[str] = set()
    try:
        tree = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    except (duckdb.Error, ValueError):
        tree = {"error": True}
    if tree.get("error"):
        words = {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", sql)}
        return sorted(known & words)

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "BASE_TABLE" and node.get("table_name"):
                found.add(node["table_name"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(tree)
    return sorted(found & known)  # a CTE name is not a table


def _check_select(con, sql: str) -> None:
    """Refuse anything but one SELECT. DuckDB's own parser decides: it can only turn a SELECT into JSON. A typo is a parser error and is left to run (it fails with DuckDB's words)."""
    tree = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if tree.get("error") and tree.get("error_type") != "parser":
        raise LakepullError("only questions that start with SELECT can be asked here: this one would change something. Nothing was run.")


def run_query(cfg: Config, sql: str, select_only: bool = False) -> QueryResult:
    """Run SQL on a read-only connection. `select_only` (the TUI) also allows one SELECT only and no file access (no read_csv, no COPY)."""
    if not cfg.db_path.is_file():
        raise LakepullError(f"no database yet at {cfg.db_path}. Save an API with `lakepull save <name> <url>` and run it with `lakepull run <name>` first.")
    con = duckdb.connect(str(cfg.db_path), read_only=True, **({"config": {"enable_external_access": False}} if select_only else {}))
    try:
        if select_only:
            _check_select(con, sql)
        known = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()}
        tables = _tables_used(con, sql, known)
        cur = con.execute(sql)
        if cur.description is None:
            return QueryResult([], [], None, False, tables=tables)
        rows = cur.fetchmany(MAX_QUERY_ROWS + 1)
        return QueryResult([d[0] for d in cur.description], rows[:MAX_QUERY_ROWS], None, len(rows) > MAX_QUERY_ROWS, tables=tables)
    except duckdb.Error as err:
        raise LakepullError(f"query failed: {err}") from err
    finally:
        con.close()


@dataclass
class TableColumns:
    text: list[str]
    number: list[str]
    every: list[str]  # all the columns a person sees (lakepull's record_hash is left out)


def table_columns(cfg: Config, name: str) -> TableColumns:
    """The columns of an API's table by kind, for the ready-made questions."""
    shown = {c: t for c, t in _require_table(cfg, name).columns.items() if c != schema.HASH_COLUMN}
    return TableColumns(
        [c for c, t in shown.items() if t.upper().startswith("VARCHAR")],
        [c for c, t in shown.items() if schema.kind(t) in ("int", "float")],
        list(shown),
    )


@dataclass
class ExportResult:
    name: str
    format: str
    path: Path
    rows: int


def export_api(cfg: Config, name: str, fmt: str, path: Path | None = None) -> ExportResult:
    info = _require_table(cfg, name)
    if fmt not in EXPORT_FORMATS:
        raise LakepullError(f"unknown export format {fmt!r}. Use one of: {', '.join(EXPORT_FORMATS)}.")
    ext = f"{name}.{fmt}"
    if path is None:
        path = cfg.data_dir / "exports" / ext  # our own folder: re-exporting replaces the file
    else:
        path = path / ext if path.is_dir() else path
        if path.exists():
            raise LakepullError(f"API {name!r}: {path} already exists and lakepull will not overwrite it. Give a different path, or delete that file first.")
    path.parent.mkdir(parents=True, exist_ok=True)
    order = _order_by(info)
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        tbl = schema.ident(name)
        con.execute(f"COPY (SELECT * FROM {tbl}{order}) TO ? {EXPORT_FORMATS[fmt]}", [str(path)])
        rows = con.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0]
    except (duckdb.Error, OSError) as err:
        raise LakepullError(f"API {name!r}: export to {path} failed ({err}). Check that the folder is writable, then try again.") from err
    finally:
        con.close()
    return ExportResult(name, fmt, path, rows)


# ---------- remove ----------


@dataclass
class Footprint:
    settings: Path | None  # the TOML, if it exists
    table_rows: int | None  # None: no table
    parquet_dir: Path | None
    parquet_files: int
    report_dir: Path | None


def footprint(cfg: Config, name: str) -> Footprint:
    check_name(name)
    rows = None
    if cfg.db_path.is_file():
        con = duckdb.connect(str(cfg.db_path), read_only=True)
        try:
            rows = con.execute(f"SELECT count(*) FROM {schema.ident(name)}").fetchone()[0]
        except duckdb.CatalogException:  # no such table
            pass
        finally:
            con.close()
    lake, reports = cfg.lake_dir / name, cfg.data_dir / "reports" / name
    return Footprint(
        apis.api_file(name) if apis.exists(name) else None,
        rows,
        lake if lake.is_dir() else None,
        sum(1 for _ in lake.rglob("*.parquet")) if lake.is_dir() else 0,
        reports if reports.is_dir() else None,
    )


def remove_api(cfg: Config, name: str, delete_data: bool = False) -> Footprint:
    """Delete the settings file; with delete_data also the table, Parquet snapshots and saved reports.

    Returns what existed before. Exported files are never touched.
    """
    fp = footprint(cfg, name)
    has_data = fp.table_rows is not None or fp.parquet_dir or fp.report_dir
    if not fp.settings and not has_data:
        apis.load(name)  # raises: no saved API named ...
    if fp.settings:
        fp.settings.unlink()
    if delete_data:
        try:
            if fp.table_rows is not None:
                con = duckdb.connect(str(cfg.db_path))
                try:
                    con.execute(f"DROP TABLE IF EXISTS {schema.ident(name)}")
                finally:
                    con.close()
            for d in (fp.parquet_dir, fp.report_dir):
                if d:
                    shutil.rmtree(d)
        except (duckdb.Error, OSError) as err:
            raise LakepullError(f"API {name!r}: the settings were removed but its data could not be fully deleted ({err}). Close anything using the database and run `lakepull remove {name}` again.") from err
    return fp


# ---------- keys ----------


def key_target(target: str) -> tuple[str | None, str]:
    """(API name or None, host) for what the user typed: a saved API's name, or a host such as api.data.gov.in."""
    if target in apis.names():
        return target, keys.host_of(apis.load(target).url)
    if "." in target and re.fullmatch(r"[A-Za-z0-9.-]+", target):
        return None, target.lower()
    apis.load(target)  # raises: no saved API named ...
    raise LakepullError(f"{target!r} is neither a saved API nor a host name.")


def apis_on_host(host: str) -> list[SavedApi]:
    out = []
    for n in apis.names():
        try:
            api = apis.load(n)
        except LakepullError:
            continue
        if keys.host_of(api.url) == host:
            out.append(api)
    return out


def api_host(name: str) -> str:
    try:
        return keys.host_of(apis.load(name).url)
    except LakepullError:
        return ""


@dataclass
class SetKeyResult:
    placement: keys.Placement | None  # None when the key was given for a host: each API records its own place
    located: keys.Located | None  # set when the place was searched for
    stored: keys.Stored
    host: str = ""
    shared_with: list[str] = field(default_factory=list)  # other saved APIs on the host that now use this key
    without_place: list[str] = field(default_factory=list)  # APIs on the host that do not know where their key goes


def _guess_placement(api: SavedApi) -> keys.Placement | None:
    """An API saved with exactly one secret name already says where its key goes (not Authorization: its prefix is unknown)."""
    headers, queries = api.auth.get("header_names", []), api.auth.get("query_params", [])
    if len(headers) + len(queries) != 1:
        return None
    return keys.Placement("header", headers[0]) if headers and headers[0].lower() != "authorization" else keys.Placement("query", queries[0]) if queries else None


def set_key(target: str, value: str, key_in: str | None = None, locate_fn=keys.locate) -> SetKeyResult:
    """Store the key for a saved API's host and record where it goes (searching for it if nobody knows). `target` may also be a host."""
    name, host = key_target(target)
    value = keys.clean_value(value)
    if name is None:
        stored = keys.store(host, value)
        return SetKeyResult(None, None, stored, host, [a.name for a in apis_on_host(host)], [a.name for a in apis_on_host(host) if a.key_placement is None])
    api = apis.load(name)
    located = None
    place = keys.parse_key_in(key_in) if key_in else api.key_placement or _guess_placement(api)
    if place is None:
        located = locate_fn(value, api.url, list(api.headers.items()))
        place = located.placement
    stored = keys.store(host, value)
    if place != api.key_placement:
        api.auth.update(needed="yes", key_in=place.text, key_prefix=place.prefix)
        apis.write(api)
    return SetKeyResult(place, located, stored, host, [a.name for a in apis_on_host(host) if a.name != name])


def release_key(name: str, host: str) -> tuple[bool, list[str]]:
    """After API `name` is removed: delete its key entry; delete the host's key only when no other saved API uses the host.
    Returns (host key deleted, names of the APIs still using it)."""
    keys.remove(name)
    others = [a.name for a in apis_on_host(host)] if host else []
    return (bool(host) and not others and keys.remove(host)), others


@dataclass
class KeyRemoved:
    removed: bool  # False when no key of the host was in the keychain
    host: str
    users: list[str]  # the saved APIs on the host, which now have no key
    env: str = ""  # an environment variable that still holds a key, "" when none


def remove_key(target: str) -> KeyRemoved:
    """Delete the host's key from the keychain (and an older entry of the API alone). `target` is a saved API's name or a host."""
    name, host = key_target(target)
    removed = keys.remove(host)
    if name:
        removed = keys.remove(name) or removed
    found = keys.get(name or "", host)
    env = found.source.removeprefix("environment variable ") if found and found.source.startswith("environment") else ""
    return KeyRemoved(removed, host, [a.name for a in apis_on_host(host)], env)


@dataclass
class KeyTest:
    ok: bool
    status: int
    source: str
    message: str
    note: str = ""  # "Using your saved key for <host>." when the key is shared


def check_key(target: str) -> KeyTest:
    """Send one request with the stored key and say whether the API accepts it. `target` may be a host: then a saved API on it is used."""
    name, host = key_target(target)
    if name is None:
        known = [a for a in apis_on_host(host) if a.key_placement]
        if not known:
            raise LakepullError(f"no saved API on {host} knows where its key goes, so there is nothing to test it against. Save one with `lakepull save`, or run `lakepull key set <api name>`.")
        name = known[0].name
    api = apis.load(name)
    key = _stored_key(api)
    if key is None:
        raise LakepullError(f"API {name!r} does not use a key, so there is nothing to test.")
    headers, url = keys.apply(key, {"Accept": "application/json", **api.headers}, api.url)
    status = keys.request_status(url, headers, key.value)
    found = keys.get(name, host)
    source, note = found.source, found.reuse_note
    if 200 <= status < 300:
        return KeyTest(True, status, source, f"The key works: the server answered {status}.", note)
    if status in (401, 403):
        return KeyTest(False, status, source, f"The server refused the key ({status}). It may be wrong, expired or revoked. Replace it with `lakepull key set {name}`.", note)
    if status == 429:
        return KeyTest(False, status, source, "The server says too many requests (429), so the key could not be checked. Wait a few minutes and test again.", note)
    return KeyTest(False, status, source, f"The server answered {status}, so the key could not be checked.", note)


# ---------- screens for the TUI (Phase 4) ----------


@dataclass
class ReportView:
    markdown: str  # the report, as the saved Markdown report reads
    problem: str = ""  # plain sentence shown above it (for example: a key is needed), empty when none
    result: probe.ProbeResult | None = None


def url_host(url: str) -> str:
    return keys.host_of(url.strip())


def probe_view(cfg: Config, url: str, name: str | None = None, probe_fn=probe.probe, key: keys.Key | None = None) -> ReportView:
    """Probe an address (or a saved API, by `name`, with its saved headers and stored key) and save the report like `probe` / `save` do.
    `key` (add_key) is used instead of a stored one."""
    headers = []
    if name:
        api = apis.load(name)
        url, headers = api.url, list(api.headers.items())
        found = None if key else keys.get(name, keys.host_of(api.url))
        if found and api.key_placement:
            key = keys.Key(api.key_placement, found.value, keys.env_var(name))
    result = probe_fn(url.strip(), headers, 2, **({"key": key} if key else {}))
    result.report_path = str(report.save_markdown(cfg.data_dir, result, subdir=name))
    problem = ""
    if result.outcome == "auth":
        problem = (
            f"This API needs a key. Press Add a key, or run `lakepull key set {name}` in a terminal, then press r."
            if name
            else f"This API needs a key. Press Add a key, or run `lakepull save <name> {url.strip()}` in a terminal: it asks for the key and finds where it goes."
        )
    return ReportView(report.to_markdown(result), problem, result)


@dataclass
class AddKeyResult:
    view: ReportView  # the probe made with the new key
    stored: keys.Stored
    place: keys.Placement
    host: str


def add_key(cfg: Config, value: str, name: str | None = None, url: str = "", probe_fn=probe.probe, locate_fn=keys.locate) -> AddKeyResult:
    """The TUI's Add a key: for a saved API (`name`) or the address being tried (`url`). Finds where the key goes if nobody knows, probes with it,
    and only when the server accepts it keeps it (keychain, shared by host, like `lakepull key set`). The key is never returned, printed or written to a file."""
    value = keys.clean_value(value)
    if name:
        api = apis.load(name)
        url, headers, known = api.url, list(api.headers.items()), api.key_placement
        place = known or _guess_placement(api)
    else:
        headers, known, place = [], None, None
    host = keys.host_of(url)
    if place is None:
        place = locate_fn(value, url, headers).placement
    view = probe_view(cfg, url, name, probe_fn, keys.Key(place, value, keys.env_var(host)))
    if view.result.outcome == "auth":
        raise LakepullError("The server did not accept that key. Check that you copied all of it, then try again. Nothing was saved.")
    if name:
        stored = set_key(name, value, None if known else place.text, locate_fn).stored
    else:
        stored = keys.store(host, value)
    return AddKeyResult(view, stored, place, host)


def saved_report(cfg: Config, name: str) -> str | None:
    """Text of the latest saved report of an API, None when there is none."""
    path = latest_report(cfg, name)
    return path.read_text(encoding="utf-8") if path else None


def saved_probe(cfg: Config, name: str) -> probe.ProbeResult | None:
    """The newest saved probe of an API as data (the .json next to its report), None when there is none or it cannot be read (old reports have no .json)."""
    path = latest_report(cfg, name)
    twin = path.with_suffix(".json") if path else None
    try:
        return probe.ProbeResult(**json.loads(twin.read_text(encoding="utf-8"))) if twin and twin.is_file() else None
    except (OSError, ValueError, TypeError):
        return None


def suggest_name(url: str) -> str:
    """A valid API name from an address: its website name without www/api and the ending (api.postalpincode.in -> postalpincode)."""
    parts = [p for p in re.split(r"[^a-z0-9]+", (urlsplit(url.strip()).hostname or "").lower()) if p]
    parts = [p for p in parts if p not in ("www", "api")]
    word = max(parts[:-1] or parts, key=len, default="") if parts else ""
    word = re.sub(r"^[0-9_]+", "", word)[:40]
    return word or "myapi"


# ---------- Home screen (Phase 4b) ----------


@dataclass
class Recent:
    name: str
    what: str  # "ran, 120 rows" / "probed, works" / "probe failed: ..."
    when: datetime  # timezone-aware


@dataclass
class HomeInfo:
    saved: int = 0
    rows: int = 0
    attention: list[tuple[str, str]] = field(default_factory=list)  # (api name, plain reason)
    recent: list[Recent] = field(default_factory=list)  # newest first, at most 5


def key_state(name: str) -> str:
    """"no key needed", "key stored" or "key missing" for a saved API."""
    api = apis.load(name)
    if api.auth.get("needed") != "yes":
        return "no key needed"
    return "key stored" if keys.get(name, keys.host_of(api.url)) else "key missing"


def key_where(name: str) -> str:
    """Where a saved API's key comes from: "" when it needs none, "missing", "keychain", or the environment variable that holds it."""
    api = apis.load(name)
    if api.auth.get("needed") != "yes":
        return ""
    found = keys.get(name, keys.host_of(api.url))
    if not found:
        return "missing"
    return found.source.removeprefix("environment variable ") if found.source.startswith("environment") else "keychain"


def _last_probe(cfg: Config, name: str) -> tuple[datetime, str] | None:
    """When the newest saved report was written and its verdict's first sentence; None when there is no report."""
    path = latest_report(cfg, name)
    if not path:
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    verdict = next((lines[i + 2] for i, l in enumerate(lines[:-2]) if l == "## Verdict"), "")
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone(), verdict.split(". ")[0].rstrip(".")


def home_info(cfg: Config) -> HomeInfo:
    """What the Home screen shows. Only what lakepull already knows: a run's time is the newest row's ingested_at, a probe's is the newest saved report.
    A failed `run` leaves no trace, so only a failed probe or a missing key is reported."""
    info = HomeInfo()
    events = []
    for s in list_apis(cfg):
        info.saved += 1
        info.rows += s.rows or 0
        probed = _last_probe(cfg, s.name)
        failed = probed and not probed[1].startswith(("Works", "Reached it"))
        if key_state(s.name) == "key missing":
            info.attention.append((s.name, "key missing"))
        elif failed:
            info.attention.append((s.name, f"last probe failed: {probed[1]}"))
        ran = (s.last_run.astimezone(), f"ran, {plural(s.rows, 'row')}") if s.last_run else None
        probe_event = (probed[0], f"probe failed: {probed[1]}" if failed else "probed, works") if probed else None
        if latest := max(filter(None, [ran, probe_event]), key=lambda e: e[0], default=None):
            events.append(Recent(s.name, latest[1], latest[0]))
    info.recent = sorted(events, key=lambda e: e.when, reverse=True)[:5]
    return info


# ---------- Home dashboard (Phase 4d) ----------


@dataclass
class Card:
    name: str
    status: str  # "Working", "Not working", "Needs a key" or "Not checked"
    returns: str  # "21 items, PostOffice"; "" when no working probe is saved
    rows: int | None  # None: never run
    updated: datetime | None  # the later of the last run and the last probe


def _returns(r: probe.ProbeResult | None) -> str:
    if not r or not r.ok:
        return ""
    rec = r.records
    if rec["kind"] == "list":
        steps = [s for s in rec["path"] if not s.isdigit()]
        return plural(rec["count"], "item") + (f", {steps[-1]}" if steps else "")
    return "1 item" if rec["kind"] == "object" else plural(rec.get("count", 0), "value") if rec["kind"] == "values" else "one value"


def dashboard(cfg: Config) -> list[Card]:
    """One card per saved API, from what is already on disk: the newest saved probe (.json twin, else the report's verdict), the key, the table."""
    out = []
    for s in list_apis(cfg):
        r = saved_probe(cfg, s.name)
        probed = _last_probe(cfg, s.name)
        if key_state(s.name) == "key missing" or (r and not r.ok and r.outcome == "auth"):
            status = "Needs a key"
        elif r:
            status = "Working" if r.ok and not r.answer_error else "Not working"
        elif probed:
            status = "Working" if probed[1].startswith("Works") else "Not working"
        else:
            status = "Not checked"
        times = [t for t in (s.last_run.astimezone() if s.last_run else None, probed[0] if probed else None) if t]
        out.append(Card(s.name, status, _returns(r), s.rows, max(times, default=None)))
    return out
