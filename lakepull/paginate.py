"""Work out how an API pages through its records.

A "hint" says how the next page could be requested:
  style: page | offset | cursor | link_header
  via:   header (Link header) | body (a key in the JSON) | url (param already in the address) | guess
  next_key: path of the JSON key holding the next link/token, or None
  next_is_url: the key holds a ready-made address (else a token to send back as `param`)
"""

import json
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from lakepull.analyze import dig

PAGE_PARAMS = ("page", "_page", "pageNumber", "page_number", "pageNo")
OFFSET_PARAMS = ("offset", "_start", "skip", "start")
LIMIT_PARAMS = ("limit", "_limit", "per_page", "pageSize", "page_size", "size", "take", "count")
# A size parameter alone in the address says how this API probably pages: (style, parameter).
SIZE_IMPLIES = {
    "_limit": [("page", "_page"), ("offset", "_start")],
    "take": [("offset", "skip")],
    "pageSize": [("page", "page")],
    "page_size": [("page", "page")],
    "size": [("page", "page")],
}

_URL_KEYS = {"next", "nexturl", "nextpageurl", "nextlink"}
_TOKEN_PARAMS = {
    "nextcursor": "cursor",
    "cursor": "cursor",
    "endcursor": "after",
    "after": "after",
    "nextpagetoken": "pageToken",
    "nexttoken": "next_token",
    "continuationtoken": "continuation_token",
}
_PAGE_KEYS = {"page", "currentpage", "totalpages", "pagecount", "lastpage", "nextpage"}
_OFFSET_KEYS = {"offset", "skip", "start"}


def _hint(style, via, param=None, next_key=None, next_is_url=False):
    return {"style": style, "via": via, "param": param, "next_key": next_key, "next_is_url": next_is_url}


def _norm(key: str) -> str:
    return key.lower().replace("_", "").replace("-", "")


def _query(url: str) -> dict:
    return dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _set_param(url: str, name: str, value) -> str:
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != name]
    pairs.append((name, str(value)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def _style_of_url(url: str) -> tuple[str, str | None]:
    q = _query(url)
    for p in PAGE_PARAMS:
        if p in q:
            return "page", p
    for p in OFFSET_PARAMS:
        if p in q:
            return "offset", p
    return "cursor", None  # an opaque link; the API decides what is in it


def _scan_body(body: dict, path: tuple, depth: int):
    """Yield hints from keys in the body. Lists (the records) are not entered."""
    for key, value in body.items():
        nk = _norm(key)
        here = path + (key,)
        if nk in _URL_KEYS and (value is None or isinstance(value, str)):
            style, param = _style_of_url(value) if value else ("cursor", None)
            yield _hint(style, "body", param, list(here), True)
        elif nk in _TOKEN_PARAMS and (value is None or isinstance(value, (str, int)) and not isinstance(value, bool)):
            yield _hint("cursor", "body", _TOKEN_PARAMS[nk], list(here))
        elif nk in _PAGE_KEYS:
            yield _hint("page", "body", "page")
        elif nk in _OFFSET_KEYS:
            yield _hint("offset", "body", "offset")
        elif isinstance(value, dict) and depth < 2:
            yield from _scan_body(value, here, depth + 1)


def find_hints(url: str, links: dict, data, kind: str) -> list[dict]:
    """Ordered ways to try for page 2: what the response offers first, plain guesses last."""
    hints = []
    if links:
        hints.append(_hint("link_header", "header", next_is_url=True))
    if isinstance(data, dict):
        hints.extend(_scan_body(data, (), 0))
    q = _query(url)
    for p in PAGE_PARAMS:
        if p in q:
            hints.append(_hint("page", "url", p))
    for p in OFFSET_PARAMS:
        if p in q:
            hints.append(_hint("offset", "url", p))
    for size, guesses in SIZE_IMPLIES.items():
        if size in q:
            hints.extend(_hint(style, "url", p) for style, p in guesses)
    if kind in ("list", "values"):
        hints.append(_hint("page", "guess", "page"))
        hints.append(_hint("offset", "guess", "offset"))
    seen, out = set(), []
    for h in hints:
        key = (h["style"], h["param"], tuple(h["next_key"] or ()))
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out


def next_url(hint: dict, cur_url: str, links: dict, data, n_records: int) -> str | None:
    """Address of the page after the one at cur_url, or None when there is no way to build one."""
    if hint["via"] == "header":
        link = links.get("next")
        return urljoin(cur_url, link["url"]) if link else None
    if hint["next_is_url"]:
        value = dig(data, hint["next_key"])
        return urljoin(cur_url, value) if isinstance(value, str) and value else None
    if hint["next_key"]:
        token = dig(data, hint["next_key"])
        return None if token in (None, "") else _set_param(cur_url, hint["param"], token)
    q = _query(cur_url)
    try:
        if hint["style"] == "page":
            return _set_param(cur_url, hint["param"], int(q.get(hint["param"], 1)) + 1)
        step = next((int(q[p]) for p in LIMIT_PARAMS if p in q), n_records)
        if step < 1:
            return None
        return _set_param(cur_url, hint["param"], int(q.get(hint["param"], 0)) + step)
    except ValueError:  # e.g. ?page=abc in the address
        return None


def differs(seen: list, new: list) -> bool:
    """True when `new` holds at least one record not already in `seen`."""
    old = {_key(x) for x in seen}
    return any(_key(x) not in old for x in new)


def _key(record) -> str:
    return json.dumps(record, sort_keys=True, default=str)
