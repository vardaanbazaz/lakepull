"""Look inside a parsed JSON body: where are the records, and what fields do they have."""

import json
from collections import Counter

from lakepull.redact import MASK, looks_secret_field, looks_secret_value, mask_url
from lakepull.text import plural

# Names that usually hold the records, used to recognise an empty list.
RECORD_KEYS = {"results", "data", "items", "records", "entries", "rows", "list", "hits", "nodes", "objects"}
MAX_DEPTH = 3
MAX_FIELDS = 100


def dig(data, path):
    """Follow a records path. A digit step into a list is an index (the "0" in ["0", "PostOffice"])."""
    for key in path:
        if isinstance(data, list) and key.isdigit():
            data = data[int(key)] if int(key) < len(data) else None
        elif isinstance(data, dict):
            data = data.get(key)
        else:
            return None
    return data


def _lists(d: dict, path: tuple):
    """Yield (path, list) for lists in d and in dicts directly inside d."""
    for key, value in d.items():
        if isinstance(value, list):
            yield path + (key,), value
        elif isinstance(value, dict) and not path:
            yield from _lists(value, path + (key,))


# Lists under these names, or made of objects with only these fields, are paging links, not records.
LINK_KEYS = {"links", "_links", "link", "pagination", "meta", "paging"}
LINK_FIELDS = {"url", "href", "label", "active", "page", "rel", "title"}


def _linky(path: tuple, lst: list) -> bool:
    if any(p.lower() in LINK_KEYS for p in path):
        return True
    return all(set(x) <= LINK_FIELDS and ({"url", "href"} & set(x)) for x in lst)


def _wrapped_records(obj: dict):
    """(path, list) when `obj` is an envelope: one list of objects plus a few plain fields, the list's objects having more fields than the envelope has.

    {"Message": "..", "Status": "..", "PostOffice": [{12 fields}, ...]} is an envelope; one real record
    {"id": 1, "name": "x", "tags": [{"a": 1}]} is not (its tags have fewer fields than the record).
    """
    found = [(k, v) for k, v in obj.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)]
    if len(found) != 1:
        return None
    key, lst = found[0]
    others = [v for k, v in obj.items() if k != key]
    if any(isinstance(v, (dict, list)) and v for v in others) or _linky((key,), lst):
        return None
    width = max(len(x) for x in lst)
    return ((key,), lst) if width > len(others) else None


ERROR_WORDS = {"error", "fail", "failed", "failure", "false"}
MESSAGE_KEYS = ("message", "msg", "error", "error_message", "detail", "description", "reason")


def answer_error(data) -> str:
    """When the answer itself says it failed (status "Error", success false) return how it says so, else "".

    Looks at the top-level object, or at the one object of a one-item list.
    """
    obj = data[0] if isinstance(data, list) and len(data) == 1 else data
    if not isinstance(obj, dict):
        return ""
    low = {k.lower(): v for k, v in obj.items()}
    says = ""
    for name in ("status", "success", "ok"):
        v = low.get(name)
        if name == "status" and isinstance(v, str) and v.strip().lower() in ERROR_WORDS:
            says = v.strip()
        elif name != "status" and (v is False or (isinstance(v, str) and v.strip().lower() in ERROR_WORDS)):
            says = f"{name} is {str(v).lower()}"
        if says:
            break
    if not says:
        return ""
    msg = next((str(low[m]).strip() for m in MESSAGE_KEYS if isinstance(low.get(m), (str, int, float)) and str(low[m]).strip()), "")
    msg = msg if len(msg) <= 120 else msg[:119] + "…"
    return f"HTTP said OK, but the answer says {says}" + (f": {msg}" + ("" if msg[-1] in ".!?…" else ".") if msg else ".")


def find_records(data):
    """Return (kind, path, records, note).

    kind: "list" (objects; may be empty), "values" (plain strings/numbers),
    "object" (one single object) or "value" (one plain value).
    note: "" or a sentence saying which of several lists was chosen.
    """
    if isinstance(data, list):
        if data and not all(isinstance(x, dict) for x in data):
            return "values", [], data, ""
        if len(data) == 1 and (inner := _wrapped_records(data[0])):
            path, lst = inner
            return "list", ["0", *path], lst, f"The answer is a list holding 1 object; the records are the {plural(len(lst), 'item')} inside it at '{'.'.join(path)}', so that list is used."
        return "list", [], data, ""
    if isinstance(data, dict):
        cands = []  # (rank, path, list); lower rank wins
        empty_named = None
        for path, lst in _lists(data, ()):
            if lst and all(isinstance(x, dict) for x in lst):
                named = path[-1].lower() in RECORD_KEYS
                rank = (_linky(path, lst), not named, -len(lst), len(path))
                cands.append((rank, path, lst))
            elif not lst and path[-1].lower() in RECORD_KEYS and empty_named is None:
                empty_named = path
        if cands:
            cands.sort(key=lambda c: c[0])
            _, path, lst = cands[0]
            note = ""
            if len(cands) > 1:
                names = [f"'{'.'.join(c[1])}' ({len(c[2])})" for c in sorted(cands, key=lambda c: c[1])]
                note = f"Found {len(cands)} lists: {', '.join(names[:-1])} and {names[-1]}; using '{'.'.join(path)}'."
            return "list", list(path), lst, note
        if empty_named:
            return "list", list(empty_named), [], ""
        return "object", [], [data], ""
    return "value", [], [data], ""


def _type(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, dict):
        return "object"
    if v and not isinstance(v[0], (list, dict)):
        return f"list of {_type(v[0])}s"
    return "list of objects" if v and isinstance(v[0], dict) else "list"


def _empty(v) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _sample(name: str, v) -> str:
    if looks_secret_field(name.rsplit(".", 1)[-1]):
        return MASK
    if isinstance(v, str) and v.startswith(("http://", "https://")):
        v = mask_url(v)
    if isinstance(v, dict):
        return "{…}"  # never dump nested content: it could hold a secret under a secret-looking name
    if isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v):
        return "[…]"
    text = json.dumps(v, ensure_ascii=False)
    return text if len(text) <= 40 else text[:39] + "…"


def analyze_fields(records: list[dict]) -> tuple[list[dict], bool]:
    """Per field: type, how many records leave it empty/null/missing, one sample. Returns (fields, truncated)."""
    types: dict[str, Counter] = {}
    present: Counter = Counter()
    empty: Counter = Counter()
    sample: dict[str, str] = {}

    def walk(obj: dict, prefix: str, depth: int):
        for key, v in obj.items():
            path = f"{prefix}.{key}" if prefix else key
            if path not in types and len(types) >= MAX_FIELDS:
                continue
            types.setdefault(path, Counter())[_type(v)] += 1
            present[path] += 1
            if _empty(v):
                empty[path] += 1
            elif path not in sample:
                sample[path] = _sample(path, v)
            if isinstance(v, dict) and depth < MAX_DEPTH:
                walk(v, path, depth + 1)

    for rec in records:
        walk(rec, "", 1)
    total = len(records)
    fields = []
    for path, counter in types.items():
        names = [t for t in counter if t != "null"]
        fields.append(
            {
                "name": path,
                "type": "/".join(sorted(names)) if names else "null",
                "empty_count": total - present[path] + empty[path],
                "total": total,
                "sample": sample.get(path, ""),
            }
        )
    return fields, len(types) >= MAX_FIELDS


PREVIEW_ROWS = 5
PREVIEW_TEXT = 200  # characters kept per value; the screen cuts shorter


def _shown(name: str, v) -> str:
    """One value as plain text for a preview: no quotes, nothing secret, nothing nested."""
    if v is None:
        return ""
    if looks_secret_field(name):
        return MASK
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, dict):
        return "…"
    if isinstance(v, list):
        return plural(len(v), "item") if v else ""
    text = str(v).replace("\n", " ")
    if text.startswith(("http://", "https://")):
        text = mask_url(text)
    elif looks_secret_value(text):
        text = MASK
    return text if len(text) <= PREVIEW_TEXT else text[: PREVIEW_TEXT - 1] + "…"


def preview_rows(records: list) -> list[dict]:
    """The first records as plain top-level text values (what a beginner's preview table shows)."""
    return [{k: _shown(k, v) for k, v in rec.items()} for rec in records[:PREVIEW_ROWS] if isinstance(rec, dict)]
