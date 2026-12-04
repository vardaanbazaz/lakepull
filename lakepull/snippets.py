"""Copy-paste code (curl, Python, JavaScript) for a probed URL.

Secret header values and secret query parameters never appear: the code reads them from
environment variables named after the header/parameter.
"""

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from lakepull.paginate import _set_param
from lakepull.redact import is_secret, split_secret_params

LOOP_PAGES = 3  # pages the loops fetch; the reader changes the number


def _env(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper() or "SECRET"


def _dq(text: str) -> str:
    """Shell double-quoted string (so $VAR still expands)."""
    return '"' + re.sub(r'(["\\`])', r"\\\1", text) + '"'


def _start(url: str, param: str | None, default: int) -> int:
    try:
        return int(dict(parse_qsl(urlsplit(url).query)).get(param, default))
    except ValueError:
        return default


def _drop_param(url: str, name: str) -> str:
    """requests adds `params` to the address instead of replacing, so a loop parameter must not be in it twice."""
    parts = urlsplit(url)
    keep = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != name]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(keep), parts.fragment))


def _py_get(path):  # value that may be missing
    return "data" + "".join(f".get({json.dumps(k)}, {{}})" for k in path[:-1]) + f".get({json.dumps(path[-1])})"


def _step(k: str) -> str:
    return k if k.isdigit() else json.dumps(k)  # a digit is a list index (see analyze.dig)


def _py_idx(path):
    return "data" + "".join(f"[{_step(k)}]" for k in path)


def _js_idx(path):
    return "data" + "".join(f"[{_step(k)}]" for k in path)


def _js_get(path):
    return "data" + "".join(f"?.[{json.dumps(k)}]" for k in path)


def _mode(pag: dict, kind: str) -> str:
    """How the loop advances: object, single (one request), page, offset, url (follow a ready-made link) or token."""
    if kind != "list":
        return "object"  # one single item: just print it
    if pag["style"] == "none":
        return "single"
    if pag["style"] in ("page", "offset"):
        return pag["style"]
    return "url" if pag["style"] == "link_header" or pag["next_is_url"] else "token"


def _envs(secret_h, secret_q) -> list[str]:
    return [s[1] for s in secret_h + secret_q]


def build(url: str, headers: list[tuple[str, str]], pag: dict, rec_path: list[str], kind: str, n_records: int, key=None) -> dict[str, str]:
    """`key` is a keys.Key: its value is never read, the code reads the variable key.env."""
    clean, qsecret = split_secret_params(url)
    plain = [(n, v) for n, v in headers if not is_secret(n, v)]
    secret_h = [(n, _env(n), "") for n, v in headers if is_secret(n, v)]  # (name, variable, text before the key)
    secret_q = [(n, _env(n)) for n in qsecret]
    if key and key.placement.place == "header":
        secret_h.append((key.placement.name, key.env, key.placement.prefix))
    elif key:
        secret_q.append((key.placement.name, key.env))
    args = (clean, plain, secret_h, secret_q, pag, rec_path, _mode(pag, kind), n_records)
    return {"curl": _curl(*args), "python": _python(*args), "javascript": _javascript(*args)}


def _curl(url, plain, secret_h, secret_q, pag, rec_path, mode, n_records):
    param = pag["param"]
    lines = []
    if secret_h or secret_q:
        names = " ".join(f"{e}='your-value'" for e in _envs(secret_h, secret_q))
        lines.append(f"# Set your secret first (do not paste it into the command): export {names}")

    def cmd(address):
        parts = ["curl -s"]
        parts += [f"-H {_dq(f'{n}: {v}')}" for n, v in plain]
        parts += [f'-H "{n}: {pre}${e}"' for n, e, pre in secret_h]
        for n, e in secret_q:
            address += ("&" if "?" in address else "?") + f"{n}=${e}"
        return " ".join(parts + [_dq(address)])

    lines.append(cmd(url))
    if mode == "page":
        lines += ["", "# Page 2:", cmd(_set_param(url, param, _start(url, param, 1) + 1))]
    elif mode == "offset":
        lines += ["", "# The records after the first page:", cmd(_set_param(url, param, _start(url, param, 0) + n_records))]
    elif pag["style"] == "link_header":
        lines += ["", '# The next page address is in the "Link" header. Add -i to see it, then repeat with that address.']
    elif mode in ("url", "token"):
        lines += ["", f"# The next page address or token is in the answer, at '{'.'.join(pag['next_key'])}'. Repeat with it."]
    return "\n".join(lines)


def _python(url, plain, secret_h, secret_q, pag, rec_path, mode, n_records):
    param, key = pag["param"], pag["next_key"]
    hdr = [f"{json.dumps(n)}: {json.dumps(v)}" for n, v in plain]
    hdr += [f"{json.dumps(n)}: " + (f"{json.dumps(pre)} + " if pre else "") + f"os.environ[{json.dumps(e)}]" for n, e, pre in secret_h]
    prm = [f"{json.dumps(n)}: os.environ[{json.dumps(e)}]" for n, e in secret_q]
    out = ["import os", "import requests", ""] if secret_h or secret_q else ["import requests", ""]
    if secret_h or secret_q:
        out += ["# Set your secret first, in the terminal:  " + " ".join(f"export {e}='your-value'" for e in _envs(secret_h, secret_q)), ""]
    shown = _drop_param(url, param) if mode in ("page", "offset", "token") else url
    out += [f"url = {json.dumps(shown)}", "headers = {" + ", ".join(hdr) + "}", "params = {" + ", ".join(prm) + "}", ""]

    def get(address):
        return [f"    response = requests.get({address}, headers=headers, params=params, timeout=10)", "    response.raise_for_status()", "    data = response.json()"]

    recs = _py_idx(rec_path)
    more = "  # change the number for more pages"
    if mode in ("object", "single"):
        body = ["response = requests.get(url, headers=headers, params=params, timeout=10)", "response.raise_for_status()", "data = response.json()"]
        body += ["print(data)"] if mode == "object" else [f"records = {recs}"]
    elif mode in ("page", "offset"):
        first = _start(url, param, 1 if mode == "page" else 0)
        loop = f"for page in range({first}, {first + LOOP_PAGES}):{more}" if mode == "page" else f"offset = {first}\nfor _ in range({LOOP_PAGES}):{more}"
        body = ["records = []", loop, f"    params[{json.dumps(param)}] = {'page' if mode == 'page' else 'offset'}"] + get("url")
        body += [f"    batch = {recs}", "    if not batch:", "        break", "    records.extend(batch)"]
        if mode == "offset":
            body.append("    offset += len(batch)")
    elif mode == "url":
        expr = 'response.links.get("next", {}).get("url")' if pag["style"] == "link_header" else _py_get(key)
        body = ["records = []", "next_url = url", f"for _ in range({LOOP_PAGES}):{more}"] + get("next_url")
        body += [f"    records.extend({recs})", f"    next_url = {expr}", "    if not next_url:", "        break"]
    else:
        body = ["records = []", f"for _ in range({LOOP_PAGES}):{more}"] + get("url")
        body += [f"    records.extend({recs})", f"    token = {_py_get(key)}", "    if not token:", "        break", f"    params[{json.dumps(param)}] = token"]
    tail = [] if mode == "object" else ["", 'print(len(records), "records")', "if records:", "    print(records[0])"]
    return "\n".join(out + body + tail)


def _javascript(url, plain, secret_h, secret_q, pag, rec_path, mode, n_records):
    param, key = pag["param"], pag["next_key"]
    hdr = [f"{json.dumps(n)}: {json.dumps(v)}" for n, v in plain]
    hdr += [f"{json.dumps(n)}: " + (f"{json.dumps(pre)} + " if pre else "") + f"process.env[{json.dumps(e)}]" for n, e, pre in secret_h]
    out = ["// Node 18 or newer (fetch is built in). Save as pull.mjs and run: node pull.mjs"]
    if secret_h or secret_q:
        out.append("// Set your secret first, in the terminal:  " + " ".join(f"export {e}='your-value'" for e in _envs(secret_h, secret_q)))
    out += [f"const url = new URL({json.dumps(url)});"]
    out += [f"url.searchParams.set({json.dumps(n)}, process.env[{json.dumps(e)}]);" for n, e in secret_q]
    out += ["const headers = {" + ", ".join(hdr) + "};", ""]
    recs = _js_idx(rec_path)
    more = "  // change the number for more pages"

    def get(address):
        return [f"  const response = await fetch({address}, {{ headers }});", "  if (!response.ok) throw new Error(`HTTP ${response.status}`);", "  const data = await response.json();"]

    if mode in ("object", "single"):
        body = [line[2:] for line in get("url")]
        body += ["console.log(data);"] if mode == "object" else [f"const records = {recs};"]
    elif mode in ("page", "offset"):
        first = _start(url, param, 1 if mode == "page" else 0)
        body = ["const records = [];", f"let {mode} = {first};", f"for (let i = 0; i < {LOOP_PAGES}; i++) {{{more}", f"  url.searchParams.set({json.dumps(param)}, {mode});"] + get("url")
        body += [f"  const batch = {recs};", "  if (batch.length === 0) break;", "  records.push(...batch);", "  page += 1;" if mode == "page" else "  offset += batch.length;", "}"]
    else:
        if pag["style"] == "link_header":
            nxt = '  next = response.headers.get("link")?.match(/<([^>]+)>;\\s*rel="next"/)?.[1];'
        elif mode == "url":
            nxt = f"  next = {_js_get(key)};"
        else:
            nxt = f"  next = {_js_get(key)};\n  if (next) url.searchParams.set({json.dumps(param)}, next);"
        body = ["const records = [];", "let next = url.toString();", f"for (let i = 0; i < {LOOP_PAGES} && next; i++) {{{more}"] + get("next" if mode == "url" else "url")
        body += [f"  records.push(...{recs});", nxt, "}"]
    tail = [] if mode == "object" else ["", 'console.log(records.length, "records");', "console.log(records[0]);"]
    return "\n".join(out + body + tail)
