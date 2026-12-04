"""Turn a ProbeResult into terminal text, a Markdown file, or JSON. No network, no probing."""

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from lakepull import terms
from lakepull.probe import ProbeResult
from lakepull.text import plural

SNIPPET_TITLES = [("curl", "curl", "bash"), ("python", "Python (requests)", "python"), ("javascript", "JavaScript (fetch)", "javascript")]


def _size(n: int, cut: bool) -> str:
    text = f"{n} bytes" if n < 1024 else f"{n / 1024:.1f} KB" if n < 1024**2 else f"{n / 1024**2:.1f} MB"
    return f"at least {text} (stopped reading)" if cut else text


def _records(r: ProbeResult) -> str:
    return plural(r.records["sampled"], "record")


def _details(r: ProbeResult) -> list[tuple[str, str]]:
    """(label, text) pairs: the plain facts, shared by every renderer."""
    out = []
    if r.response:
        resp = r.response
        out += [
            ("Status", f"HTTP {resp['status']} {resp['reason']}"),
            ("Response time", f"{resp['ms']} ms"),
            ("Size", _size(resp["size_bytes"], resp["size_cut"])),
            ("Content type", resp["content_type"] or "not stated"),
        ]
        out.append(("Needs a key?", f"{r.auth['needed']}. {r.auth['detail']}"))
    rec = r.records
    if rec:
        where = f"inside the answer, at '{'.'.join(rec['path'])}'" if rec["path"] else "at the top level of the answer"
        if rec["kind"] == "list":
            text = f"A list {where}: {plural(rec['count'], 'record')} on the first page."
        elif rec["kind"] == "values":
            text = f"A list {where} of plain values: {rec['count']}."
        elif rec["kind"] == "object":
            text = "The answer is one single object (one record), not a list."
        else:
            text = "The answer is a single plain value."
        out.append(("Where the records are", text))
        if rec["kind"] in ("list", "values"):
            p = r.pagination
            label = "none found" if p["style"] == "none" else f"{p['style'].replace('_', ' ')} ({p['confidence']})"
            out.append(("Pagination", f"{label}. {p['detail']}"))
    if r.response:
        out.append(("Rate limit", r.rate_limit["summary"]))
        for name, value in r.rate_limit["headers"].items():
            out.append((f"  header {name}", value))
        out.append(("CORS (can a web page call it?)", ("Yes. " if r.cors["allowed"] else "No. ") + r.cors["detail"]))
    if r.headers_sent:
        sent = ", ".join(f"{k}: {v}" for k, v in r.headers_sent.items())
        out.append(("Headers you sent", sent + " (secret values are hidden)"))
    extra = " plus one retry after a timeout" if r.retried else ""
    out.append(("Requests made", f"{r.requests_made} (limit: {r.pages_requested + 1}{extra})"))
    out += [("Note", n) for n in r.notes]
    return out


def _content(r: ProbeResult) -> dict:
    """Everything a report says, in order, with no formatting yet."""
    details = _details(r)
    text = "\n".join([r.verdict] + [f"{k} {v}" for k, v in details])
    fields = [
        (f["name"], f["type"], "always empty" if f["empty_count"] == f["total"] and f["total"] > 1 else "never empty" if f["empty_count"] == 0 else f"{f['empty_count']} of {f['total']} empty", f["sample"])
        for f in r.fields
    ]
    return {"details": details, "fields": fields, "terms": terms.used_in(text)}


def to_json(r: ProbeResult) -> str:
    return json.dumps(r.to_dict(), indent=2, ensure_ascii=False)


def to_terminal(r: ProbeResult) -> str:
    c = _content(r)
    out = [f"Probe: {r.url}", "", "VERDICT", r.verdict, "", "DETAILS"]
    width = max(len(k.strip()) for k, _ in c["details"]) + 2
    out += [f"{k.rstrip():<{width}}{v}" if not k.startswith(" ") else f"{k.rstrip():<{width + 2}}{v}" for k, v in c["details"]]
    if c["fields"]:
        out += ["", f"FIELDS (from {_records(r)})"]
        w = [max(len(row[i]) for row in c["fields"] + [("name", "type", "empty?", "example")]) for i in range(3)]
        out.append("  ".join(h.ljust(n) for h, n in zip(("name", "type", "empty?"), w)) + "  example")
        out += ["  ".join(row[i].ljust(w[i]) for i in range(3)) + "  " + row[3] for row in c["fields"]]
        if r.fields_truncated:
            out.append("(only the first fields are shown)")
    if c["terms"]:
        out += ["", "WHAT THESE TERMS MEAN"] + [f"- {t['term']}: {t['meaning']}" for t in c["terms"]]
    for key, title, _ in SNIPPET_TITLES:
        if r.snippets:
            out += ["", f"COPY-PASTE: {title}", *("    " + line for line in r.snippets[key].splitlines())]
    return "\n".join(out)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(r: ProbeResult) -> str:
    c = _content(r)
    out = [f"# Probe: {r.url}", "", f"_Probed {r.probed_at} with lakepull._", "", "## Verdict", "", r.verdict, "", "## Details", ""]
    out += [f"- **{k.strip()}:** {v}" for k, v in c["details"]]
    if c["fields"]:
        out += ["", f"## Fields (from {_records(r)})", "", "| Name | Type | Empty? | Example |", "| --- | --- | --- | --- |"]
        out += [f"| `{_cell(n)}` | {t} | {e} | `{_cell(s)}` |" if s else f"| `{_cell(n)}` | {t} | {e} | |" for n, t, e, s in c["fields"]]
        if r.fields_truncated:
            out.append("\n_Only the first fields are shown._")
    if c["terms"]:
        out += ["", "## What these terms mean", ""] + [f"- **{t['term']}:** {t['meaning']}" for t in c["terms"]]
    if r.snippets:
        out += ["", "## Copy-paste code"]
        for key, title, lang in SNIPPET_TITLES:
            out += ["", f"### {title}", "", f"```{lang}", r.snippets[key], "```"]
    return "\n".join(out) + "\n"


def save_markdown(data_dir: Path, r: ProbeResult, subdir: str | None = None) -> Path:
    """Write the Markdown report (and a .json twin of the same probe) to <data_dir>/reports/[subdir/]; return the Markdown path."""
    parts = urlsplit(r.url)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", f"{parts.hostname or 'url'}{parts.path}").strip("-")[:60] or "probe"
    folder = data_dir / "reports" / subdir if subdir else data_dir / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{slug}_{datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]}.md"
    path.write_text(to_markdown(r), encoding="utf-8")
    path.with_suffix(".json").write_text(to_json(r), encoding="utf-8")  # the beginner screens read this back (engine.py:saved_probe)
    return path
