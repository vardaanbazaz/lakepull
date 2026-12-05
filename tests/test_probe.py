import json
import re
import shutil
import socket
import subprocess
import sys

import pytest

from conftest import Resp, Site
from lakepull import cli, config, probe, report
from lakepull.errors import LakepullError

SECRET = "SuperSecret123XYZ"


def rows(start, n=3):
    return [{"id": i, "name": f"item {i}", "note": None, "tags": ["a"], "owner": {"id": i, "email": ""}} for i in range(start, start + n)]


def run(site, path="/items", **kw):
    kw.setdefault("timeout", 3)
    return probe.probe(site.url(path), **kw)


# ---- what it finds ----


def test_plain_list(site):
    site.route = lambda req: Resp(rows(1), headers={"Access-Control-Allow-Origin": "*", "X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "59"})
    r = run(site)
    assert r.ok and r.outcome == "ok"
    assert r.records["kind"] == "list" and r.records["path"] == [] and r.records["count"] == 3
    f = {x["name"]: x for x in r.fields}
    assert f["id"]["type"] == "integer" and f["id"]["empty_count"] == 0 and f["id"]["sample"] == "1"
    assert f["note"]["type"] == "null" and f["note"]["empty_count"] == 3
    assert f["tags"]["type"] == "list of strings"
    assert f["owner.email"]["empty_count"] == 3  # nested, shown with a dotted name
    assert r.verdict.startswith("Works, no key needed. Returns a list of 3 items")
    assert "2 are always empty" in r.verdict  # note, owner.email
    assert r.auth["needed"] == "no"
    assert r.cors["allowed"] is True
    assert "limit: 60" in r.rate_limit["summary"] and "remaining: 59" in r.rate_limit["summary"]
    assert 3 <= len(r.verdict.split(". ")) <= 6


def test_wrapped_object_finds_main_array(site):
    site.route = lambda req: Resp({"status": "ok", "tags": ["x", "y"], "data": {"items": rows(1, 4), "small": [{"a": 1}]}})
    r = run(site, pages=1)
    assert r.records["path"] == ["data", "items"] and r.records["count"] == 4


def test_single_object_is_not_a_list(site):
    site.route = lambda req: Resp({"id": 1, "name": "x", "topics": ["a", "b"], "owner": {"login": "me"}})
    r = run(site)
    assert r.records["kind"] == "object" and r.pagination["style"] == "none"
    assert len(site.requests) == 1  # no pointless page guessing for one object
    assert "one single item" in r.verdict


# ---- pagination ----


def test_page_number_confirmed(site):
    site.route = lambda req: Resp(rows(1 + 10 * (int(req.query.get("page", 1)) - 1)))
    r = run(site, pages=3)
    assert (r.pagination["style"], r.pagination["confidence"], r.pagination["param"]) == ("page", "confirmed", "page")
    assert r.records["sampled"] == 9 and r.records["pages_sampled"] == 3
    assert len(site.requests) == 3
    assert "?page=2" in r.pagination["detail"]


def test_offset_confirmed(site):
    # ignores page=, honours offset=
    site.route = lambda req: Resp(rows(1 + int(req.query.get("offset", 0))))
    r = run(site, pages=2)
    assert (r.pagination["style"], r.pagination["confidence"]) == ("offset", "confirmed")
    assert len(site.requests) == 3  # first, page guess, offset guess


def test_cursor_confirmed(site):
    def route(req):
        if req.query.get("cursor") == "abc":
            return Resp({"items": rows(10), "meta": {"next_cursor": None}})
        return Resp({"items": rows(1), "meta": {"next_cursor": "abc"}})

    site.route = route
    r = run(site)
    assert (r.pagination["style"], r.pagination["confidence"], r.pagination["param"]) == ("cursor", "confirmed", "cursor")
    assert r.pagination["next_key"] == ["meta", "next_cursor"]


def test_next_url_in_body_is_followed(site):
    site.route = lambda req: Resp(
        {"results": rows(10), "next": None} if req.query.get("offset") == "3" else {"results": rows(1), "next": site.url("/items?offset=3&limit=3")}
    )
    r = run(site)
    assert (r.pagination["style"], r.pagination["confidence"], r.pagination["param"]) == ("offset", "confirmed", "offset")
    assert r.pagination["next_is_url"] is True


def test_link_header_confirmed(site):
    def route(req):
        if req.query.get("p") == "2":
            return Resp(rows(10))
        return Resp(rows(1), headers={"Link": f'<{site.url("/items?p=2")}>; rel="next"'})

    site.route = route
    r = run(site)
    assert (r.pagination["style"], r.pagination["confidence"]) == ("link_header", "confirmed")


def test_no_pagination_and_request_budget(site):
    site.route = lambda req: Resp(rows(1))  # ignores every parameter
    r = run(site, pages=2)
    assert r.pagination["style"] == "none"
    assert len(site.requests) == 3 == r.requests_made  # pages + 1, never more
    assert "No sign of pagination" in r.verdict


def test_guessed_when_next_page_is_the_same(site):
    site.route = lambda req: Resp({"items": rows(1), "next_cursor": "zzz"})  # offers a cursor, but it changes nothing
    r = run(site)
    assert (r.pagination["style"], r.pagination["confidence"]) == ("cursor", "guessed")
    assert "guess" in r.verdict


def test_budget_never_exceeded_with_many_pages(site):
    site.route = lambda req: Resp(rows(1 + 10 * (int(req.query.get("page", 1)) - 1)))
    r = run(site, pages=5)
    assert len(site.requests) <= 6


# ---- polite client ----


def test_user_agent_and_origin_sent(site):
    site.route = lambda req: Resp(rows(1))
    run(site, pages=1)
    assert site.requests[0].headers["User-Agent"].startswith("lakepull/")
    assert site.requests[0].headers["Origin"]


def test_user_cannot_replace_user_agent(site):
    site.route = lambda req: Resp(rows(1))
    run(site, pages=1, headers=[("User-Agent", "evil")])
    assert site.requests[0].headers["User-Agent"].startswith("lakepull/")


def test_429_stops_immediately_with_retry_after(site):
    site.route = lambda req: Resp({"error": "slow down"}, status=429, headers={"Retry-After": "30"})
    r = run(site, pages=5)
    assert r.outcome == "rate_limited" and not r.ok
    assert len(site.requests) == 1
    assert "30 seconds" in r.verdict and "429" in r.verdict
    assert r.rate_limit["headers"]["Retry-After"] == "30"


def test_429_on_page_two_keeps_what_was_found(site):
    site.route = lambda req: Resp(rows(1)) if "page" not in req.query else Resp({}, status=429)
    r = run(site, pages=4)
    assert r.ok and len(site.requests) == 2
    assert any("429" in n for n in r.notes)


def test_headers_not_sent_to_another_host(site):
    other = Site()
    try:
        other.route = lambda req: Resp(rows(1))
        site.route = lambda req: Resp(None, status=302, headers={"Location": other.url("/items")})
        r = run(site, pages=1, headers=[("X-Api-Key", SECRET)])
        assert r.ok
        assert site.requests[0].headers["X-Api-Key"] == SECRET
        assert "X-Api-Key" not in other.requests[0].headers
    finally:
        other.close()


def test_huge_answer_is_cut(site, monkeypatch):
    monkeypatch.setattr(probe, "MAX_BYTES", 500)
    site.route = lambda req: Resp(rows(1, 200))
    r = run(site)
    assert r.outcome == "too_big" and "5 MB" in r.verdict


# ---- errors: what happened and what to try ----


def test_401_needs_key(site):
    site.route = lambda req: Resp({"error": "no"}, status=401, headers={"WWW-Authenticate": 'Bearer realm="api"'})
    r = run(site)
    assert r.outcome == "auth" and not r.ok and r.auth["needed"] == "yes"
    assert "--key-env" in r.problem["next"] and "401" in r.verdict
    assert r.snippets  # so the user can see how to send the key


def test_403_with_key_says_key_rejected(site):
    site.route = lambda req: Resp({}, status=403)
    r = run(site, headers=[("X-Api-Key", SECRET)])
    assert r.outcome == "auth" and "not accepted" in r.verdict and SECRET not in json.dumps(r.to_dict())


def test_404(site):
    site.route = lambda req: Resp({"error": "nope"}, status=404)
    r = run(site)
    assert r.outcome == "not_found" and "Check the address" in r.verdict


def test_500(site):
    site.route = lambda req: Resp("oops", status=503, ctype="text/plain")
    r = run(site)
    assert r.outcome == "http_error" and "try again" in r.verdict.lower()
    assert len(site.requests) == 1  # no retries


def test_html_page(site):
    site.route = lambda req: Resp("<!DOCTYPE html><html><body>Hi</body></html>", ctype="text/html")
    r = run(site)
    assert r.outcome == "html" and "web page" in r.verdict and "documentation" in r.verdict


def test_html_with_json_content_type_still_html(site):
    site.route = lambda req: Resp("<html>login</html>", ctype="application/json")
    assert run(site).outcome == "html"


@pytest.mark.parametrize(
    "body, ctype, word",
    [("<?xml version='1.0'?><a/>", "application/xml", "XML"), ("a,b\n1,2", "text/csv", "CSV"), ("hello", "text/plain", "plain text"), ("", "application/json", "empty")],
)
def test_not_json_is_not_supported_yet(site, body, ctype, word):
    site.route = lambda req: Resp(body, ctype=ctype)
    r = run(site)
    assert r.outcome == "not_json" and "Not supported yet" in r.verdict and word in r.verdict


def test_empty_list(site):
    site.route = lambda req: Resp({"results": []})
    r = run(site)
    assert r.outcome == "empty" and not r.ok and "0 items" in r.verdict
    assert len(site.requests) == 1


def test_timeout(site):
    site.route = lambda req: Resp(rows(1), delay=1.0)
    r = run(site, timeout=0.2)
    assert r.outcome == "timeout" and "0.2 seconds" in r.verdict and "Try again" in r.verdict
    assert len(site.requests) == 2 and r.retried  # one retry, no more


def test_dns_failure(monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    r = probe.probe("https://no-such-host.example/items", timeout=2)
    assert r.outcome == "dns" and "no-such-host.example" in r.verdict and "spelling" in r.verdict


def test_connection_refused_leaks_no_secret():
    s = Site()
    url = s.url(f"/items?api_key={SECRET}")
    s.close()
    r = probe.probe(url, headers=[("X-Api-Key", SECRET)], timeout=2)
    assert r.outcome == "connection" and not r.ok and "refused" in r.verdict.lower()
    assert SECRET not in "\n".join([report.to_terminal(r), report.to_markdown(r), report.to_json(r)])


def test_python_snippet_really_pages(site, tmp_path):
    """Run the generated code: page=1 in the address must not be sent twice."""
    site.route = lambda req: Resp(rows(1 + 3 * (int(req.query.get("page", 1)) - 1)))
    r = run(site, path="/items?page=1&per_page=3")
    code = r.snippets["python"]
    path = tmp_path / "snippet.py"
    path.write_text(code + '\nprint("distinct", len({x["id"] for x in records}))\n')
    done = subprocess.run([sys.executable, "-I", str(path)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert "9 records" in done.stdout and "distinct 9" in done.stdout
    assert all(len(re.findall(r"(?<![A-Za-z_])page=", q.raw)) == 1 for q in site.requests[-3:])


def test_bad_inputs():
    with pytest.raises(LakepullError, match="https://"):
        probe.probe("api.example.com/x")
    with pytest.raises(LakepullError, match="between 1 and 5"):
        probe.probe("https://x.test/", pages=6)
    with pytest.raises(LakepullError, match="Name: value"):
        probe.parse_headers(["nocolon"])
    assert probe.parse_headers(["X-Key:  abc "]) == [("X-Key", "abc")]


# ---- secrets ----


def test_secrets_never_printed_or_saved(site, tmp_path):
    site.route = lambda req: Resp([{"id": 1, "echo": {"api_key": SECRET}}])
    r = run(site, path=f"/items?api_key={SECRET}&q=1", headers=[("Authorization", f"Bearer {SECRET}"), ("X-Api-Key", SECRET), ("Accept-Language", "en")])
    assert site.requests[0].headers["Authorization"] == f"Bearer {SECRET}"  # really sent
    assert site.requests[0].query["api_key"] == SECRET
    everything = "\n".join([report.to_json(r), report.to_markdown(r), report.to_terminal(r), *r.snippets.values()])
    assert SECRET not in everything
    assert r.headers_sent["Authorization"] == "***" and r.headers_sent["Accept-Language"] == "en"
    assert "api_key=***" in r.url
    assert next(x for x in r.fields if x["name"] == "echo.api_key")["sample"] == "***"
    saved = report.save_markdown(tmp_path, r)
    assert SECRET not in saved.read_text()
    py = r.snippets["python"]
    assert 'os.environ["AUTHORIZATION"]' in py and 'os.environ["X_API_KEY"]' in py and 'os.environ["API_KEY"]' in py
    assert '"Accept-Language": "en"' in py  # harmless headers stay visible


# ---- snippets ----


def _node_accepts(code, tmp_path):
    """Syntax-check JavaScript with node when it is installed."""
    if not shutil.which("node"):
        return
    path = tmp_path / "snippet.mjs"
    path.write_text(code)
    done = subprocess.run(["node", "--single-threaded", "--check", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_snippets_are_correct_for_the_url(site, tmp_path):
    site.route = lambda req: Resp({"data": rows(1 + 10 * (int(req.query.get("page", 1)) - 1))})
    r = run(site, path="/items?limit=5", headers=[("X-Api-Key", SECRET)])
    s = r.snippets
    assert site.url("/items?limit=5") in s["curl"] and "$X_API_KEY" in s["curl"] and "page=2" in s["curl"]
    assert s["curl"].count("curl -s") == 2
    compile(s["python"], "snippet.py", "exec")  # valid Python
    _node_accepts(s["javascript"], tmp_path)
    assert 'params["page"] = page' in s["python"] and 'data["data"]' in s["python"] and "raise_for_status" in s["python"]
    assert "await fetch(" in s["javascript"] and 'searchParams.set("page", page)' in s["javascript"] and 'data["data"]' in s["javascript"]
    assert 'process.env["X_API_KEY"]' in s["javascript"]


@pytest.mark.parametrize("which", ["cursor", "link", "single", "object"])
def test_snippet_variants_compile(site, which, tmp_path):
    def route(req):
        if which == "cursor":
            return Resp({"items": rows(1), "paging": {"next_cursor": "abc"}} if not req.query.get("cursor") else {"items": rows(9), "paging": {"next_cursor": None}})
        if which == "link":
            return Resp(rows(1), headers={"Link": f'<{site.url("/items?p=2")}>; rel="next"'}) if not req.query.get("p") else Resp(rows(9))
        if which == "object":
            return Resp({"id": 1})
        return Resp(rows(1))

    site.route = route
    r = run(site)
    compile(r.snippets["python"], "snippet.py", "exec")
    _node_accepts(r.snippets["javascript"], tmp_path)
    assert r.snippets["javascript"].count("{") == r.snippets["javascript"].count("}")
    if which == "cursor":
        assert 'params["cursor"] = token' in r.snippets["python"] and '.get("paging", {}).get("next_cursor")' in r.snippets["python"]
        assert "?.[\"paging\"]?.[\"next_cursor\"]" in r.snippets["javascript"]
    if which == "link":
        assert 'response.links.get("next"' in r.snippets["python"] and 'rel="next"' in r.snippets["javascript"]


# ---- report ----


def test_terms_only_for_words_used(site):
    site.route = lambda req: Resp(rows(1))
    text = report.to_markdown(run(site))
    assert "## What these terms mean" in text
    terms_section = text.split("## What these terms mean")[1].split("## Copy-paste")[0]
    assert "**record:**" in terms_section and "**field:**" in terms_section and "**CORS:**" in terms_section
    assert "**cursor:**" not in terms_section and "**401:**" not in terms_section


def test_terms_follow_the_report(site):
    site.route = lambda req: Resp({}, status=401)
    text = report.to_terminal(run(site))
    assert "- 401:" in text and "- API key:" in text and "- cursor:" not in text


def test_renderers_agree_on_the_verdict(site):
    site.route = lambda req: Resp(rows(1))
    r = run(site)
    assert r.verdict in report.to_terminal(r) and r.verdict in report.to_markdown(r)
    assert json.loads(report.to_json(r))["verdict"] == r.verdict


# ---- CLI ----


def test_cli_probe_works_with_no_setup(site, capsys):
    site.route = lambda req: Resp(rows(1))
    assert not config.config_file().exists()
    assert cli.main(["probe", site.url(), "--pages", "1"]) == 0
    out = capsys.readouterr().out
    assert "VERDICT" in out and "WHAT THESE TERMS MEAN" in out and "COPY-PASTE: curl" in out
    path = out.strip().splitlines()[-1].removeprefix("Report saved: ")
    assert path.endswith(".md") and "reports" in path
    assert config.config_file().is_file()
    assert "## Verdict" in open(path).read()


def test_cli_json_and_exit_code(site, capsys):
    site.route = lambda req: Resp({}, status=404)
    assert cli.main(["probe", site.url(), "--json"]) == 0  # a report was made, so 0
    cap = capsys.readouterr()
    data = json.loads(cap.out)  # stdout is pure JSON
    assert data["outcome"] == "not_found" and data["report_path"] in cap.err


def test_cli_header_and_pages_flags(site, capsys):
    site.route = lambda req: Resp(rows(1))
    assert cli.main(["probe", site.url(), "--header", "X-Api-Key: " + SECRET, "--header", "Accept-Language: en", "--json", "--pages", "1"]) == 0
    assert site.requests[0].headers["Accept-Language"] == "en"
    assert SECRET not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["probe", site.url(), "--pages", "6"])
    assert cli.main(["probe", site.url(), "--header", "oops"]) == 2
    assert cli.main(["probe", "not a url"]) == 1


# ---- fixes round: timeout retry, slow, exit codes, rate limit words, pagination names, value masking ----


def test_timeout_retried_once_then_works(site):
    calls = []

    def route(req):
        calls.append(1)
        return Resp(rows(1), delay=1.0 if len(calls) == 1 else 0)

    site.route = route
    r = run(site, timeout=0.3, pages=1)
    assert r.ok and r.retried and "retry" in dict(report._details(r))["Requests made"]


def test_other_errors_are_not_retried(site):
    site.route = lambda req: Resp({}, status=500)
    run(site)
    assert len(site.requests) == 1


def test_default_timeout_is_20_seconds():
    assert probe.TIMEOUT == 20


def test_slow_response_is_called_out(site, monkeypatch):
    monkeypatch.setattr(probe, "SLOW_MS", 20)
    site.route = lambda req: Resp(rows(1), delay=0.06)
    r = run(site, pages=1)
    assert re.search(r"Slow: took \d+\.\d s\.", r.verdict) and "Answered in" not in r.verdict
    assert len(r.verdict.split(". ")) <= 6
    site.route = lambda req: Resp(rows(1))
    assert "Slow" not in run(site, pages=1).verdict


def test_exit_codes(site, monkeypatch, capsys):
    def code(*argv):
        c = cli.main(["probe", *argv])
        capsys.readouterr()
        return c

    for resp in (Resp({}, status=401), Resp({}, status=403), Resp({}, status=404), Resp({"results": []}), Resp("<html></html>", ctype="text/html"), Resp("a,b", ctype="text/csv")):
        site.route = lambda req, resp=resp: resp
        assert code(site.url()) == 0, resp.status
    dead = Site()
    refused = dead.url()
    dead.close()
    assert code(refused) == 1
    assert code("not a url") == 1
    site.route = lambda req: Resp(rows(1), delay=1.0)
    monkeypatch.setattr(probe, "TIMEOUT", 0.2)
    assert code(site.url()) == 1
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror(-2, "Name or service not known")))
    assert code("https://no-such-host.example/") == 1
    assert code(site.url(), "--header", "oops") == 2
    with pytest.raises(SystemExit) as exc:
        cli.main(["probe", site.url(), "--pages", "0"])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "headers, key, words",
    [
        ({"RateLimit-Policy": "100;w=3600", "RateLimit-Limit": "100"}, False, "Limit: 100 requests per hour without a key."),
        ({"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "50", "X-RateLimit-Reset": "{in30min}"}, False, "Limit: 60 requests, probably per hour, without a key."),
        ({"X-RateLimit-Limit": "60", "X-RateLimit-Reset": "{in30min}"}, True, "Limit: 60 requests, probably per hour, with your key."),
        ({"X-RateLimit-Limit": "30", "X-RateLimit-Reset": "40"}, False, "probably per minute"),
        ({"RateLimit": "limit=500, remaining=9, reset=40"}, False, "Limit: 500 requests, probably per minute, without a key."),
        ({"X-RateLimit-Limit": "120"}, False, "Limit: 120 requests (the time period is not stated) without a key."),
    ],
)
def test_rate_limit_in_verdict(site, headers, key, words):
    import time

    headers = {k: v.replace("{in30min}", str(int(time.time()) + 1800)) for k, v in headers.items()}
    site.route = lambda req: Resp(rows(1), headers=headers)
    r = run(site, pages=1, headers=[("X-Api-Key", "abc")] if key else [])
    assert words in r.verdict
    assert len(r.verdict.split(". ")) <= 6


def test_no_limit_headers_no_limit_sentence(site):
    site.route = lambda req: Resp(rows(1))
    assert "Limit:" not in run(site, pages=1).verdict


@pytest.mark.parametrize(
    "query, style, param",
    [
        ("_page=1", "page", "_page"),
        ("_start=0&_limit=3", "offset", "_start"),
        ("_limit=3", "page", "_page"),  # size alone implies json-server paging
        ("take=3", "offset", "skip"),
        ("size=3", "page", "page"),
        ("pageSize=3", "page", "page"),
        ("page_size=3", "page", "page"),
        ("skip=0&take=3", "offset", "skip"),
        ("start=0&size=3", "offset", "start"),
    ],
)
def test_more_pagination_names(site, query, style, param):
    def route(req):
        q = req.query
        step = int(next((q[k] for k in ("_limit", "take", "size", "pageSize", "page_size") if k in q), 3))
        if param in ("_page", "page"):
            first = (int(q.get(param, 1)) - 1) * step + 1
        else:
            first = int(q.get(param, 0)) + 1
        return Resp(rows(first, step))

    site.route = route
    r = run(site, path="/items?" + query)
    assert (r.pagination["style"], r.pagination["param"], r.pagination["confidence"]) == (style, param, "confirmed"), r.pagination


@pytest.mark.parametrize(
    "value",
    ["sk_live_abcdef", "pk_test_123", "ghp_abcdefgh", "github_pat_11ABC", "AKIAIOSFODNN7EXAMPLE", "xoxb-123-456", "Bearer abc.def", "bearer x", "Zx9Kq2Lm4Pv7Rt1Ws5Yb8Nc3Hd6Jf0Ga"],
)
def test_key_shaped_values_are_masked_whatever_the_name(site, value):
    site.route = lambda req: Resp(rows(1))
    r = run(site, path=f"/items?harmless={value.replace(' ', '%20')}", pages=1, headers=[("X-Foo", value), ("Accept-Language", "en")])
    everything = "\n".join([report.to_json(r), report.to_markdown(r), report.to_terminal(r), *r.snippets.values()])
    assert value not in everything and value.replace(" ", "%20") not in everything
    assert r.headers_sent == {"X-Foo": "***", "Accept-Language": "en"}
    assert 'os.environ["X_FOO"]' in r.snippets["python"] and 'os.environ["HARMLESS"]' in r.snippets["python"]


def test_ordinary_values_are_not_masked(site):
    ids = ["ae7b3174-8be8-4d53-a3a5-9b8240970eea", "en-US,en;q=0.9", "application/json", "a" * 40, "12345678901234567890123456789012"]
    from lakepull.redact import is_secret

    assert not any(is_secret("X-Thing", v) for v in ids)  # UUID, plain words, letters only, digits only


def test_bad_header_message_does_not_echo_a_key(capsys):
    assert cli.main(["probe", "https://x.test/", "--header", "sk_live_abcdef0123456789"]) == 2
    err = capsys.readouterr().err
    assert "sk_live" not in err and "Name: value" in err


# ---- Laravel-style body: data + links ----


def test_laravel_body_picks_data_not_links_and_still_pages(site):
    def route(req):
        page = int(req.query.get("page", 1))
        links = [{"url": None, "label": "&laquo; Previous", "active": False}] + [
            {"url": f"http://x/?page={n}", "label": str(n), "active": n == page} for n in range(1, 15)
        ]
        return Resp({"current_page": page, "data": rows(page * 10, 3), "last_page": 5, "links": links, "next_page_url": f"http://x/?page={page + 1}"})

    site.route = route
    r = run(site)
    assert r.records["path"] == ["data"] and r.records["count"] == 3
    assert r.pagination["style"] != "none" and r.pagination["confidence"] == "confirmed"
    assert any("'data' (3)" in n and "'links' (15)" in n and "using 'data'" in n for n in r.notes)
    assert "label" not in {f["name"] for f in r.fields}
