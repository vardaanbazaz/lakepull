"""probe: politely look at one JSON API address and describe what it does.

`probe()` returns one `ProbeResult` (plain data, no secrets, no printing). Turning it into
text, Markdown or JSON is the job of `report.py`; a web UI can use the same object.
"""

import json
import re
import socket
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from urllib.parse import urljoin, urlsplit

import requests
import urllib3

from lakepull import analyze, http, keys, paginate, snippets
from lakepull.errors import LakepullError, UsageError
from lakepull.redact import MASK, is_secret, looks_secret_value, mask_headers, mask_url
from lakepull.text import plural

MAX_PAGES = 5
MAX_BYTES = 5_000_000
MAX_REDIRECTS = 3
TIMEOUT = 20.0  # seconds per request; one retry, on timeout only
SLOW_MS = 3000
# Outcomes where nothing could be probed at all (exit code 1). Everything else produced a report (exit 0).
COULD_NOT_PROBE = {"dns", "connection", "ssl", "timeout"}
# Some servers only send CORS headers when the request says which website it comes from.
ORIGIN = "https://lakepull.example"

# outcome -> (title, what happened, what to try). {x} placeholders are filled by _fail().
PROBLEMS = {
    "not_found": (
        "Not found (404).",
        "The server answered, but there is nothing at this address.",
        "Check the address for typos, and look in the API's documentation for the exact path (it often looks like /v1/items).",
    ),
    "auth": (
        "This API needs a key or login ({status}).",
        "The server refused the request because it wants proof of who you are, usually an API key.{keyhint}",
        'Get a key in the API\'s documentation (many are free), then run again in a terminal and paste it when asked (it stays hidden), or put it in an environment variable and add --key-env VARIABLE_NAME. lakepull finds where the key goes; to say it yourself add --key-in header:X-API-Key or --key-in query:api_key.',
    ),
    "rate_limited": (
        "Too many requests (429).",
        "The API says you asked too often and refuses more for now. lakepull stopped at once and did not retry.",
        "{wait} Some APIs allow more requests when you use an API key.",
    ),
    "timeout": (
        "The server did not answer in time.",
        "No reply came within {timeout:g} seconds, even after trying a second time.",
        "Try again in a minute. If it keeps happening, the API may be down or very slow. Check the API's status page or open the address in a browser.",
    ),
    "dns": (
        "That website name could not be found.",
        "The name '{host}' could not be looked up (DNS failed).",
        "Check the spelling of the address and check your internet connection.",
    ),
    "ssl": (
        "The secure connection failed.",
        "The website's HTTPS certificate could not be trusted: {detail}",
        "Check the address. If the site is yours, check its certificate. Do not turn security off just to get past this.",
    ),
    "connection": (
        "Could not connect.",
        "The connection to '{host}' failed: {detail}",
        "Check the address (and port) and your internet connection, then try again.",
    ),
    "html": (
        "This is a web page, not an API.",
        "The address returned HTML (a page for people to read), not JSON data.",
        "Look in the API's documentation for the real API address. It often contains /api/ or /v1/ or starts with api.",
    ),
    "not_json": (
        "Not supported yet.",
        "The address returned {kind}, not JSON. lakepull only understands JSON APIs for now.",
        'Look in the API\'s documentation for a JSON version. Some APIs send JSON only when asked: try --header "Accept: application/json".',
    ),
    "too_big": (
        "The answer is too big.",
        "The response is larger than 5 MB, so lakepull stopped reading it to protect your memory and the API.",
        "Ask for less. Look in the documentation for a limit or per_page option and add it to the address, for example ?limit=20.",
    ),
    "empty": (
        "It answered, but the list is empty.",
        "The API replied fine, but the list of records has 0 items, so there is nothing to describe.",
        "Try another address, or add search filters to it. If the documentation shows an example address, try that one. Some APIs return nothing until you give a parameter.",
    ),
    "http_error": (
        "The server answered with an error ({status}).",
        "{what}",
        "{next}",
    ),
}


@dataclass
class ProbeResult:
    url: str  # secrets masked
    probed_at: str
    pages_requested: int
    outcome: str = "ok"  # ok | not_found | auth | rate_limited | timeout | dns | ssl | connection | html | not_json | too_big | empty | http_error
    ok: bool = True
    verdict: str = ""
    problem: dict | None = None  # {title, what, next}
    requests_made: int = 0
    response: dict | None = None  # status, reason, ms, size_bytes, size_cut, content_type, final_url
    auth: dict = field(default_factory=dict)  # needed: yes | probably | no, detail
    records: dict = field(default_factory=dict)  # kind, path, count, sampled, pages_sampled
    fields: list = field(default_factory=list)
    fields_truncated: bool = False
    retried: bool = False  # the first request timed out and was sent once more
    pagination: dict = field(default_factory=lambda: _no_pagination("Not checked."))
    rate_limit: dict = field(default_factory=dict)  # headers, summary
    cors: dict = field(default_factory=dict)  # allowed, value, detail
    headers_sent: dict = field(default_factory=dict)  # secrets masked
    answer_error: str = ""  # HTTP was 2xx but the answer itself says it failed
    notes: list = field(default_factory=list)
    snippets: dict = field(default_factory=dict)
    report_path: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _no_pagination(detail: str) -> dict:
    return {"style": "none", "confidence": "guessed", "param": None, "next_key": None, "next_is_url": False, "via": None, "detail": detail}


# ---------- input ----------


def parse_headers(items: list[str]) -> list[tuple[str, str]]:
    out = []
    for item in items:
        name, sep, value = item.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", name):
            raise UsageError(f'bad --header {_hide(item)!r}. Write it as "Name: value", for example "X-API-Key: abc123".')
        if re.search(r"[\r\n]", value):
            raise UsageError(f"bad --header {name!r}: the value cannot contain a line break.")
        out.append((name, value))
    return out


def _hide(item: str) -> str:
    name = item.partition(":")[0]
    return "***" if is_secret(name, item) or looks_secret_value(item) else item


def _check_url(url: str) -> str:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        hint = f" Did you mean https://{url}?" if "://" not in url and "." in url else ""
        raise LakepullError(f"{url!r} is not a web address lakepull can open. It must start with http:// or https://.{hint}")
    return url


# ---------- network ----------


class _OutOfRequests(Exception):
    """The request budget is used up."""


class _NetError(Exception):
    def __init__(self, kind: str, err: Exception):
        super().__init__(type(err).__name__)  # never str(err): requests errors contain the full address, key included
        self.kind = kind
        self.detail = _root_cause(err)


@dataclass
class _Page:
    url: str
    status: int
    reason: str
    headers: object
    links: dict
    body: bytes
    cut: bool
    ms: int
    data: object = None


def _causes(err: Exception):
    """The error and what it wraps. requests hides the real cause behind urllib3 retry errors."""
    stack, seen = [err], set()
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        inner = [e.__cause__, e.__context__, getattr(e, "reason", None), *(a for a in e.args if isinstance(a, BaseException))]
        stack.extend(x for x in inner if isinstance(x, BaseException))


def _root_cause(err: Exception) -> str:
    """The innermost error (e.g. 'Connection refused'), which never carries the address."""
    inner = [e for e in _causes(err) if type(e).__module__.split(".")[0] not in ("requests", "urllib3")]
    return f"{type(inner[-1]).__name__}: {inner[-1]}"[:200] if inner else "the server could not be reached"


def _classify(err: Exception) -> str:
    if isinstance(err, requests.exceptions.SSLError):
        return "ssl"
    chain = list(_causes(err))
    # DNS first: urllib3's NameResolutionError is (oddly) a kind of timeout error.
    if any(isinstance(e, (socket.gaierror, urllib3.exceptions.NameResolutionError)) for e in chain):
        return "dns"
    # Not urllib3's TimeoutError: its NewConnectionError ("refused") is a subclass of it.
    if any(isinstance(e, (requests.Timeout, TimeoutError, urllib3.exceptions.ReadTimeoutError)) for e in chain):
        return "timeout"  # TimeoutError is socket.timeout
    text = str(err).lower()
    if any(p in text for p in ("name or service not known", "failed to resolve", "nodename nor servname", "getaddrinfo failed", "name resolution")):
        return "dns"
    return "connection"


def read_capped(resp) -> tuple[bytes, bool]:
    buf = bytearray()
    for chunk in resp.iter_content(65536):
        buf += chunk
        if len(buf) > MAX_BYTES:
            return bytes(buf[:MAX_BYTES]), True
    return bytes(buf), False


class _Client:
    """Sends at most `budget` requests. No retries. The user's headers go only to the original host."""

    def __init__(self, url: str, headers: list[tuple[str, str]], timeout: float, budget: int, key: keys.Key | None = None):
        self.session = http.make_session(0)  # 0 retries: a retry is an extra request
        self.host = urlsplit(url).netloc
        self.user = [(n, v) for n, v in headers if n.lower() != "user-agent"]  # lakepull's User-Agent stays
        self.timeout, self.budget, self.made = timeout, budget, 0
        self.key = key
        self.retried = False

    def get(self, url: str) -> _Page:
        for _ in range(MAX_REDIRECTS + 1):
            if self.made >= self.budget:
                raise _OutOfRequests
            self.made += 1
            headers = {"Accept": "application/json", "Origin": ORIGIN}
            send = url
            if urlsplit(url).netloc == self.host:
                headers.update(self.user)
                headers, send = keys.apply(self.key, headers, url)  # the key never goes to another host
            start = time.perf_counter()
            try:
                # shortcut: timeout applies per read, not to the whole download; fine for a 5 MB cap
                with self.session.get(send, headers=headers, timeout=self.timeout, stream=True, allow_redirects=False) as resp:
                    body, cut = read_capped(resp)
                    page = _Page(
                        url, resp.status_code, resp.reason or HTTPStatus(resp.status_code).phrase,
                        resp.headers, resp.links, body, cut, round((time.perf_counter() - start) * 1000),
                    )
            except requests.RequestException as err:
                net = _NetError(_classify(err), err)
                if net.kind == "timeout" and not self.retried:
                    self.retried = True  # the one retry; it is on top of the page budget
                    self.budget += 1
                    continue
                raise net from err
            location = page.headers.get("Location")
            if 300 <= page.status < 400 and location:
                url = urljoin(url, location)
                continue
            return page
        return page  # too many redirects: report the last 3xx


def _parse(page: _Page) -> bool:
    try:
        page.data = json.loads(page.body.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return False
    return True


def _sniff(content_type: str, body: bytes) -> str:
    ct, head = content_type.lower(), body[:400].lstrip().lower()
    if "html" in ct or head.startswith((b"<!doctype html", b"<html")) or b"<html" in head:
        return "html"
    if not body.strip():
        return "nothing (an empty answer)"
    if "xml" in ct or head.startswith(b"<?xml"):
        return "XML"
    if "csv" in ct:
        return "CSV"
    if "ndjson" in ct or "jsonl" in ct:
        return "newline-separated JSON (NDJSON)"
    if ct.startswith(("image/", "audio/", "video/")) or any(w in ct for w in ("pdf", "zip", "octet-stream")):
        return "a file download"
    if ct.startswith("text/"):
        return "plain text"
    return "something that is not JSON"


# ---------- report pieces ----------


def _fail(r: ProbeResult, outcome: str, **fmt) -> None:
    title, what, nxt = (s.format(**fmt) for s in PROBLEMS[outcome])
    r.outcome, r.ok = outcome, False
    r.problem = {"title": title, "what": what, "next": nxt}
    r.verdict = f"{title} {what} {nxt}"


def _fill_response(r: ProbeResult, page: _Page) -> None:
    r.response = {
        "status": page.status,
        "reason": page.reason,
        "ms": page.ms,
        "size_bytes": len(page.body),
        "size_cut": page.cut,
        "content_type": page.headers.get("Content-Type", ""),
        "final_url": mask_url(page.url),
    }
    h = page.headers
    www = h.get("WWW-Authenticate")
    if page.status == 401:
        r.auth = {"needed": "yes", "detail": "The server answered 401, which means it wants a key or login." + (f" It asked for: {www}." if www else "")}
    elif page.status == 403:
        r.auth = {"needed": "probably", "detail": "The server answered 403, which usually means a key is needed, or you are blocked."}
    elif www:
        r.auth = {"needed": "maybe", "detail": f"The request worked, but the server also offers a login method ({www})."}
    else:
        r.auth = {"needed": "no", "detail": "The request worked without any login or key."}

    prefixes = ("x-ratelimit", "ratelimit", "x-rate-limit", "retry-after")
    rl = {k: v for k, v in h.items() if k.lower().startswith(prefixes)}
    r.rate_limit = {"headers": rl, "summary": _rate_summary(rl), **_rate_facts(rl)}

    allow = h.get("Access-Control-Allow-Origin")
    if allow in ("*", ORIGIN):
        r.cors = {"allowed": True, "value": allow, "detail": "A web page can call this API directly from the browser."}
    elif allow:
        r.cors = {"allowed": False, "value": allow, "detail": f"Only the website {allow} may call this API from a browser."}
    else:
        r.cors = {"allowed": False, "value": None, "detail": "The server did not say it allows browsers. A web page's JavaScript probably cannot call it directly; a proxy or a small server of your own can."}


def _rate_summary(rl: dict) -> str:
    if not rl:
        return "The server sent no rate-limit information. That does not mean there is no limit; check the documentation."
    low = {k.lower(): v for k, v in rl.items()}
    parts = []
    for word in ("limit", "remaining", "reset"):
        value = next((v for k, v in low.items() if k.endswith(word)), None)
        if value is None:
            continue
        if word == "reset" and value.isdigit() and int(value) > 1_000_000_000:
            value = datetime.fromtimestamp(int(value), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        parts.append(f"{word}: {value}")
    if "retry-after" in low:
        parts.append(f"retry-after: {low['retry-after']}")
    return ", ".join(parts) or "Rate-limit headers were sent; see the list."


_PERIODS = ((60, "minute"), (3600, "hour"), (86400, "day"))


def _period(seconds: float, exact: bool) -> str | None:
    """Plain name for a window length. A window that is not a whole minute/hour/day is only named when exact."""
    for size, name in _PERIODS:
        if (seconds == size) if exact else (seconds <= size):
            return name
    return f"{int(seconds)} seconds" if exact else None


def _rate_facts(rl: dict) -> dict:
    """limit (int|None), period ('hour'...|None) and whether the period is exact or guessed from the reset time."""
    low = {k.lower(): v for k, v in rl.items()}
    limit = next((int(v) for k, v in low.items() if k.endswith("limit") and v.strip().isdigit()), None)
    combined = " ".join(v for k, v in low.items() if k.endswith("ratelimit"))  # e.g. "limit=100, remaining=99, reset=60"
    if limit is None and (m := re.search(r"limit=(\d+)", combined)):
        limit = int(m.group(1))
    policy = low.get("ratelimit-policy", "")  # e.g. "100;w=3600"
    if m := re.search(r"(\d+)\s*;\s*w=(\d+)", policy):
        return {"limit": limit or int(m.group(1)), "period": _period(int(m.group(2)), True), "period_exact": True}
    reset = next((v for k, v in low.items() if k.endswith("reset") and v.strip().isdigit()), None)
    if reset is None and (m := re.search(r"reset=(\d+)", combined)):
        reset = m.group(1)
    if limit is None:
        return {"limit": None, "period": None, "period_exact": False}
    if reset is None:
        return {"limit": limit, "period": None, "period_exact": False}
    wait = int(reset) - time.time() if int(reset) > 1_000_000_000 else int(reset)
    return {"limit": limit, "period": _period(wait, False) if wait > 0 else None, "period_exact": False}


def _limit_sentence(r: ProbeResult, sent_secret: bool) -> str | None:
    rl = r.rate_limit
    if not rl.get("limit"):
        return None
    who = "with your key" if sent_secret else "without a key"
    n = f"{rl['limit']:,}"
    if rl["period"] and rl["period_exact"]:
        return f"Limit: {n} requests per {rl['period']} {who}."
    if rl["period"]:
        return f"Limit: {n} requests, probably per {rl['period']}, {who}."
    return f"Limit: {n} requests (the time period is not stated) {who}."


def _wait_text(page: _Page) -> str:
    value = page.headers.get("Retry-After", "")
    if value.isdigit():
        return f"The API asks you to wait {value} seconds (its Retry-After header)."
    return f"The API asks you to wait until {value} (its Retry-After header)." if value else "Wait a few minutes before trying again."


def _how(h: dict) -> str:
    key = ".".join(h["next_key"] or [])
    style, param = h["style"], h["param"]
    if style == "page":
        return f"page numbers. Add ?{param}=2 to the address for the second page."
    if style == "offset":
        return f"an offset. Add ?{param}=<number of records to skip> to the address."
    if style == "link_header":
        return "a Link header. Each answer carries the address of the next page in its headers."
    if h["next_is_url"]:
        return f"a cursor. Each answer holds a ready-made link to the next page, at '{key}'."
    return f"a cursor. Each answer holds a bookmark at '{key}' that you send back as '{param}' to get the next page."


def _found(hint: dict, confidence: str, detail: str) -> dict:
    return {**hint, "confidence": confidence, "detail": detail}


def _records_of(page: _Page, rec_path: list[str]) -> list | None:
    if not 200 <= page.status < 300 or not _parse(page):
        return None
    recs = analyze.dig(page.data, rec_path) if rec_path else page.data
    return recs if isinstance(recs, list) else None


def _explore(client, url, first, rec_path, kind, records, pages, notes) -> tuple[list[list], dict]:
    """Try to fetch page 2 (and on up to `pages`). Returns (record batches, pagination finding)."""
    batches = [records]
    hints = paginate.find_hints(url, first.links, first.data, kind)
    offered = None  # first hint the API itself suggested
    for hint in hints:
        nxt = paginate.next_url(hint, url, first.links, first.data, len(records))
        if nxt is None:
            if hint["via"] in ("header", "body") and offered is None:
                return batches, _found(hint, "guessed", f"The API seems to use {_how(hint)} But this answer has no link to a next page, so it was probably the last or only page.")
            continue
        if hint["via"] != "guess" and offered is None:
            offered = hint
        try:
            page = client.get(nxt)
        except (_OutOfRequests, _NetError) as err:
            notes.append("Stopped looking for more pages: " + ("the request limit was reached." if isinstance(err, _OutOfRequests) else "the connection failed."))
            break
        if page.status == 429:
            notes.append("Stopped looking for more pages: the API answered 429 (too many requests).")
            break
        recs = _records_of(page, rec_path)
        if recs is None or not paginate.differs(records, recs):
            continue
        if len(batches) < pages:
            batches.append(recs)
        cur = (nxt, page, recs)
        while len(batches) < pages:
            nxt = paginate.next_url(hint, cur[0], cur[1].links, cur[1].data, len(cur[2]))
            if nxt is None:
                break
            try:
                page = client.get(nxt)
            except (_OutOfRequests, _NetError):
                break
            recs = _records_of(page, rec_path)
            if page.status == 429:
                notes.append("Stopped fetching pages: the API answered 429 (too many requests).")
                break
            if recs is None or not paginate.differs([x for b in batches for x in b], recs):
                break
            batches.append(recs)
            cur = (nxt, page, recs)
        return batches, _found(hint, "confirmed", f"Page 2 was fetched and held different records. This API uses {_how(hint)}")
    if offered:
        return batches, _found(offered, "guessed", f"The answer points to {_how(offered)} But fetching the next page did not return new records, so this is a guess.")
    return batches, _no_pagination("No sign of pagination: no next-page link in the answer, and page numbers or an offset added to the address changed nothing.")


# ---------- verdict ----------


def _verdict(r: ProbeResult, sent_secret: bool) -> str:
    rec, pag = r.records, r.pagination
    out = [("Reached it" if r.answer_error else "Works") + (", with the key you gave." if sent_secret else ", no key needed.")]
    if r.answer_error:
        out.append(f"Warning: {r.answer_error}")
    n = rec["count"]
    if rec["kind"] == "list":
        out.append(f"Returns a list of {plural(n, 'item')}" + (" per page." if pag["style"] != "none" else "."))
    elif rec["kind"] == "values":
        out.append(f"Returns a list of {plural(n, 'plain value')} (not records with fields).")
    elif rec["kind"] == "object":
        out.append("Returns one single item (an object), not a list.")
    else:
        out.append("Returns just one plain value, not records.")
    if r.fields:
        always = sum(1 for f in r.fields if f["empty_count"] == f["total"])
        word = "always empty" if rec["sampled"] > 1 else "empty"
        total = f"{len(r.fields)} or more fields" if r.fields_truncated else plural(len(r.fields), "field")
        out.append(f"It has {total}" + (f"; {always} {'is' if always == 1 else 'are'} {word}." if always else "; none are always empty." if rec["sampled"] > 1 else "."))
    if rec["kind"] in ("list", "values"):
        if pag["style"] == "none":
            out.append("No sign of pagination, so this may be everything.")
        elif pag["confidence"] == "confirmed":
            out.append(f"More pages exist ({_pag_name(pag)}, confirmed).")
        else:
            out.append(f"It may use {_pag_name(pag)}, but that is a guess.")
    if limit := _limit_sentence(r, sent_secret):
        out.append(limit)
    ms = r.response["ms"]
    out.append(f"Slow: took {ms / 1000:.1f} s." if ms > SLOW_MS else f"Answered in {ms} ms.")
    return " ".join(out)


def _pag_name(pag: dict) -> str:
    return {"page": "page numbers", "offset": "an offset", "cursor": "a cursor", "link_header": "a Link header"}[pag["style"]]


# ---------- main ----------


def probe(url: str, headers: list[tuple[str, str]] = (), pages: int = 2, timeout: float | None = None, key: keys.Key | None = None) -> ProbeResult:
    """Look at `url` with at most pages+1 requests (+1 retry after a timeout). Never raises for what the server does."""
    timeout = TIMEOUT if timeout is None else timeout
    url = _check_url(url)
    if not 1 <= pages <= MAX_PAGES:
        raise LakepullError(f"--pages must be between 1 and {MAX_PAGES}, got {pages}.")
    headers = list(headers)
    r = ProbeResult(
        url=mask_url(url),
        probed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        pages_requested=pages,
        headers_sent=mask_headers(dict(headers)),
    )
    if key:  # only where the key goes is recorded, never its value
        if key.placement.place == "header":
            r.headers_sent[key.placement.name] = MASK
        r.notes.append(f"A key was sent as the {key.placement.words}.")
    sent_secret = bool(key) or any(is_secret(n, v) for n, v in headers)
    client = _Client(url, headers, timeout, pages + 1, key)
    host = urlsplit(url).netloc.rsplit("@", 1)[-1]
    try:
        first = client.get(url)
    except _NetError as err:
        _fail(r, err.kind, host=host, timeout=timeout, detail=err.detail)
        r.requests_made, r.retried = client.made, client.retried
        return r
    _fill_response(r, first)
    status = first.status
    ct = first.headers.get("Content-Type", "")

    if status == 429:
        _fail(r, "rate_limited", wait=_wait_text(first))
    elif status in (401, 403):
        keyhint = " The key you sent was not accepted." if sent_secret else ""
        _fail(r, "auth", status=status, keyhint=keyhint)
    elif status == 404:
        _fail(r, "not_found")
    elif not 200 <= status < 300:
        if 300 <= status < 400:
            what, nxt = "The address redirects somewhere lakepull could not follow (too many redirects, or no new address).", "Open the address in a browser and use the address it ends up at."
        elif status >= 500:
            what, nxt = "The API's own server had a problem. That is not your fault.", "Wait a few minutes and try again. If it keeps failing, check the API's status page."
        else:
            what, nxt = "The API rejected the request.", "Check the address and any required parameters in the API's documentation."
        _fail(r, "http_error", status=status, what=what, next=nxt)
    elif first.cut:
        _fail(r, "too_big")
    elif not _parse(first):
        kind = _sniff(ct, first.body)
        if kind == "html":
            _fail(r, "html")
        else:
            _fail(r, "not_json", kind=kind)

    if r.ok:
        _analyze(r, client, url, first, pages)
    r.requests_made, r.retried = client.made, client.retried
    if r.response and r.outcome in ("ok", "empty", "auth", "rate_limited"):
        r.snippets = snippets.build(url, headers, r.pagination, r.records.get("path", []), r.records.get("kind", "object"), r.records.get("count", 0), key)
    if r.ok:
        r.verdict = _verdict(r, sent_secret)
    return r


def _analyze(r: ProbeResult, client: _Client, url: str, first: _Page, pages: int) -> None:
    r.answer_error = analyze.answer_error(first.data)
    kind, path, records, note = analyze.find_records(first.data)
    if note:
        r.notes.append(note)
    r.records = {"kind": kind, "path": path, "count": len(records), "sampled": len(records), "pages_sampled": 1}
    if kind == "list" and not records:
        _fail(r, "empty")
        return
    batches, r.pagination = _explore(client, url, first, path, kind, records, pages, r.notes)
    sample = [x for b in batches[:pages] for x in b]
    r.records.update(sampled=len(sample), pages_sampled=min(len(batches), pages))
    if kind in ("list", "object"):
        r.fields, r.fields_truncated = analyze.analyze_fields(sample)
