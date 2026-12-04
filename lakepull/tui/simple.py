"""Plain-words view of a ProbeResult for Simple mode. No Textual here and no jargon: every sentence is meant for someone who has never used an API."""

from datetime import datetime

from lakepull.probe import SLOW_MS, ProbeResult
from lakepull.text import plural

CELL = 25  # characters per value in the preview
MAX_COLS = 6
NAMES = 6  # field names listed in the summary
SAID_OK = "HTTP said OK, but the answer says "  # analyze.answer_error starts like this; the rest is the API's own words

# probe outcome -> what happened, in plain words
REASONS = {
    "not_found": "Nothing was found at this address. Check it for typos.",
    "rate_limited": "It says you asked too many times. Wait a few minutes and try again.",
    "timeout": "It did not answer in time. Try again in a minute.",
    "dropped": "It hung up before answering. Try again in a minute.",
    "dns": "That website name does not exist. Check the spelling and your internet connection.",
    "ssl": "The secure connection failed, so lakepull stopped.",
    "connection": "lakepull could not connect. Check the address and your internet connection.",
    "html": "This address is a web page for people, not an API. Look in the API's guide for its real address.",
    "not_json": "This address answers in a format lakepull cannot read yet.",
    "too_big": "The answer is too big to read. Ask for less in the address.",
    "empty": "It answered, but the list was empty. Try another address.",
    "http_error": "The server reported an error. Try again later, or check the address.",
}


def ago(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return "never"
    secs = int(((now or datetime.now().astimezone()) - when).total_seconds())
    if secs < 60:
        return "just now"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if secs >= size:
            return f"{secs // size} {unit} ago"
    return "just now"


def checked(r: ProbeResult) -> str:
    return f"Checked {ago(datetime.fromisoformat(r.probed_at))}"


def top_fields(r: ProbeResult) -> list[str]:
    return [f["name"] for f in r.fields if "." not in f["name"]]


def _and_more(names: list[str], shown: int) -> str:
    head = ", ".join(names[:shown])
    return head + (f" and {len(names) - shown} more" if len(names) > shown else "")


def verdict(r: ProbeResult) -> tuple[str, str]:
    """(kind, one line). kind is works, key or broken."""
    if r.ok and r.answer_error:
        said = r.answer_error.removeprefix(SAID_OK)
        return "broken", f"✗ Not working: it answered, but what it says is: {said}"
    if r.ok:
        return "works", "✓ This API works."
    if r.outcome == "auth":
        return "key", "✗ This API needs a key."
    return "broken", "✗ This API is not working."


def why(r: ProbeResult, problem: str = "") -> str:
    """Text under the verdict line: what to know. `problem` is the engine's own plain sentence (for a key)."""
    if r.ok:
        return summary(r)
    if r.outcome == "auth":
        return "The server wants a key before it answers. Most APIs give one for free on their website. " + problem
    return REASONS.get(r.outcome, "It did not work.")


def summary(r: ProbeResult) -> str:
    rec, n = r.records, r.records["count"]
    names = top_fields(r)
    if rec["kind"] == "list":
        called = f' called "{[s for s in rec["path"] if not s.isdigit()][-1]}"' if [s for s in rec["path"] if not s.isdigit()] else ""
        out = [f"It returns {plural(n, 'item')}{called}."]
        if names:
            out.append(f"Each one has {plural(len(names), 'field')}: {_and_more(names, NAMES)}.")
    elif rec["kind"] == "object":
        out = ["It returns one item."]
        if names:
            out.append(f"It has {plural(len(names), 'field')}: {_and_more(names, NAMES)}.")
    elif rec["kind"] == "values":
        out = [f"It returns a plain list of {plural(n, 'value')}."]
    else:
        out = ["It returns just one plain value."]
    pag = r.pagination
    if rec["kind"] in ("list", "values"):
        how = {"none": "It sends everything at once", "confirmed": "It sends the items in pages, so this is only the first page"}.get(
            "none" if pag["style"] == "none" else pag["confidence"], "It may send the items in pages, so there may be more than this"
        )
    else:
        how = "It sends it all at once"
    secs = r.response["ms"] / 1000
    out.append(f"{how}, and answered in {secs:.1f} seconds." if secs >= 0.05 else f"{how}, and answered almost at once.")
    return " ".join(out)


def preview(r: ProbeResult, width: int = 10_000) -> tuple[list[str], list[list[str]], int]:
    """(columns, rows, hidden): the first records, top-level values only, at most MAX_COLS columns (fewer when `width` characters cannot hold them), values cut to CELL characters."""
    if not r.preview:
        return [], [], 0
    cols = list(r.preview[0])
    rows = [[_cut(rec.get(c, "")) for c in cols] for rec in r.preview]
    keep, used = 0, 0
    for i, c in enumerate(cols[:MAX_COLS]):
        used += max(len(c), *(len(row[i]) for row in rows)) + 2
        if used > width and keep >= 2:
            break
        keep += 1
    return cols[:keep], [row[:keep] for row in rows], len(cols) - keep


def _cut(text: str) -> str:
    return text if len(text) <= CELL else text[: CELL - 1] + "…"


def more_line(r: ProbeResult, shown_rows: int, hidden_cols: int) -> str:
    left = r.records.get("count", 0) - shown_rows
    parts = [f"... {left} more" if left > 0 else ""]
    if hidden_cols:
        parts.append(f"{plural(hidden_cols, 'more field')} not shown here")
    return "  ·  ".join(p for p in parts if p)


def warnings(r: ProbeResult) -> list[str]:
    if not r.ok:
        return []
    out = []
    if r.response["ms"] > SLOW_MS:
        out.append(f"It is slow: it took {r.response['ms'] / 1000:.1f} seconds to answer.")
    if limit := r.rate_limit.get("limit"):
        per = f" per {r.rate_limit['period']}" if r.rate_limit.get("period") else ""
        out.append(f"It only lets you ask {limit:,} times{per}, so go easy.")
    empty = [f["name"] for f in r.fields if "." not in f["name"] and f["empty_count"] == f["total"]]
    if empty:
        out.append(f"{'These fields are' if len(empty) > 1 else 'This field is'} always empty: {_and_more(empty, 3)}.")
    return out


def saveable(r: ProbeResult | None) -> bool:
    return bool(r and r.ok and not r.answer_error and r.records["kind"] == "list" and r.fields)


def next_step(r: ProbeResult | None, saved: bool, has_rows: bool) -> str:
    if r is None:
        return "Next: press r to check this API again." if saved else "Next: pick an API on the left, or press Home."
    if not r.ok or r.answer_error:
        return "Next: add the key as shown above, then press r." if r.outcome == "auth" and not r.ok else "Next: fix the address and press r to try again, or go Home and paste another."
    if saved:
        return "Next: press See the data to look at the rows." if has_rows else "Next: press Load data now to download the items."
    if saveable(r):
        return "Next: press Save this API to keep it, or Get the code to use it in your own program."
    return "Next: press Get the code to use this in your own program."
