"""API keys: the prompt, finding where a key goes, the keychain and its fallback, the key commands.

Nothing here touches the internet or the real keychain (conftest swaps in an in-memory one).
"""

import dataclasses

import keyring
import pytest
from keyring.backends import fail

from lakepull import apis, cli, engine, keys, probe
from lakepull.errors import LakepullError
from conftest import Resp, item, paged

HOST = "127.0.0.1"  # the host of the test site: keys are stored under it
KEY = "plainkey-value-77"  # has a hyphen and is short: only its place (not its look) says it is secret
ASK = "This API needs a key. Paste it (it will be hidden), or press Enter to skip."


def keyed(place, name, prefix="", items=None, status=401):
    """Route that answers only when the key is where it should be."""
    inner = paged(items or [item(1), item(2)], per_page=5)

    def route(req):
        got = req.headers.get(name) if place == "header" else req.query.get(name)
        return inner(req) if got == prefix + KEY else Resp({"error": "no"}, status=status)

    return route


def sent_key(req):
    return KEY in (req.raw + str(req.headers))


@pytest.fixture
def terminal(monkeypatch):
    """A fake terminal: the hidden prompt returns what the test says and remembers what it was asked."""
    asked, answers = [], []
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": (asked.append(prompt), answers.pop(0))[1])
    return asked, answers


def everything_on_disk(tmp_path):
    return b"\n".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())


def assert_no_key_anywhere(tmp_path, capsys=None, *texts):
    assert KEY.encode() not in everything_on_disk(tmp_path)
    for t in texts:
        assert KEY not in t
    if capsys:
        c = capsys.readouterr()
        assert KEY not in c.out + c.err


# ---------- the prompt ----------


def test_prompt_flow_save_finds_place_stores_key_and_run_uses_it(cfg_ready, site, terminal, fake_keyring, tmp_path, capsys):
    asked, answers = terminal
    answers.append(KEY)
    site.route = keyed("header", "X-API-Key")
    assert cli.main(["save", "k", site.url()]) == 0
    out = capsys.readouterr()
    assert asked == [ASK + "\n> "]
    assert "Found where the key goes: header X-API-Key (attempt 2 of 9)" in out.out
    assert "stored in your system keychain" in out.out
    assert fake_keyring.store == {("lakepull", HOST): KEY}
    api = apis.load("k")
    assert api.auth["key_in"] == "header:X-API-Key" and "key_prefix" not in api.auth
    assert KEY not in out.out + out.err
    assert cli.main(["run", "k"]) == 0 and "fetched 2 records" in capsys.readouterr().out
    assert_no_key_anywhere(tmp_path)


def test_pressing_enter_skips_and_saves_nothing(cfg_ready, site, terminal, capsys):
    terminal[1].append("")
    site.route = keyed("header", "X-API-Key")
    assert cli.main(["save", "k", site.url()]) == 1
    assert "Nothing saved for API 'k'" in capsys.readouterr().err
    assert apis.names() == []


def test_without_a_terminal_it_explains_key_env(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_is_interactive", lambda: False)
    site.route = keyed("header", "X-API-Key")
    assert cli.main(["save", "k", site.url()]) == 1
    err = capsys.readouterr().err
    assert "no terminal" in err and "--key-env MY_KEY" in err and apis.names() == []


def test_probe_asks_too_and_uses_the_key_for_that_probe_only(cfg_ready, site, terminal, fake_keyring, capsys, tmp_path):
    terminal[1].append(KEY)
    site.route = keyed("query", "api_key")
    assert cli.main(["probe", site.url()]) == 0
    out = capsys.readouterr()
    assert "query parameter api_key (attempt 3 of 9)" in out.out and "Works, with the key you gave" in out.out
    assert fake_keyring.store == {}  # probe has no name to keep a key under
    assert_no_key_anywhere(tmp_path)
    assert KEY not in out.out + out.err


def test_probe_without_terminal_or_key_explains(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_is_interactive", lambda: False)
    site.route = keyed("header", "X-API-Key")
    assert cli.main(["probe", site.url()]) == 0
    assert "--key-env MY_KEY" in capsys.readouterr().err


# ---------- finding where the key goes ----------


@pytest.mark.parametrize(
    "place,name,prefix,attempt",
    [("header", "Authorization", "Bearer ", 1), ("header", "X-API-Key", "", 2), ("query", "api_key", "", 3), ("query", "api-key", "", 4),
     ("query", "apikey", "", 5), ("query", "key", "", 6), ("query", "appid", "", 7), ("query", "access_key", "", 8), ("query", "token", "", 9)],
)
def test_search_order_and_stop_at_first_success(site, place, name, prefix, attempt):
    site.route = keyed(place, name, prefix)
    found = keys.locate(KEY, site.url())
    assert (found.placement.place, found.placement.name, found.placement.prefix, found.attempts) == (place, name, prefix, attempt)
    assert len(site.requests) == attempt  # stopped at the first success


def test_attempt_limit_is_nine_requests(site):
    site.route = lambda req: Resp({}, status=401)
    with pytest.raises(keys.KeyNotAccepted, match=r"all 9 places.*--key-in header:<Name> or query:<name>"):
        keys.locate(KEY, site.url())
    assert len(site.requests) == 9


def test_attempt_limit_holds_with_a_longer_list(site, monkeypatch):
    monkeypatch.setattr(keys, "CANDIDATES", keys.CANDIDATES + tuple(keys.Placement("query", f"extra{i}") for i in range(5)))
    site.route = lambda req: Resp({}, status=403)
    with pytest.raises(keys.KeyNotAccepted):
        keys.locate(KEY, site.url())
    assert len(site.requests) == 9


@pytest.mark.parametrize("status", [429, 500, 404])
def test_search_stops_when_the_answer_says_nothing_about_the_key(site, status):
    site.route = lambda req: Resp({}, status=status)
    with pytest.raises(keys.KeyNotAccepted, match=f"answered {status}"):
        keys.locate(KEY, site.url())
    assert len(site.requests) == 1


def test_search_error_never_shows_the_key():
    with pytest.raises(LakepullError) as err:
        keys.locate(KEY, "http://127.0.0.1:1/x")  # nothing listens there
    assert KEY not in str(err.value)


def test_bearer_prefix_is_saved_and_sent(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setenv("MY_KEY", KEY)
    site.route = keyed("header", "Authorization", "Bearer ")
    assert cli.main(["save", "b", site.url(), "--key-env", "MY_KEY"]) == 0
    assert 'key_prefix = "Bearer "' in apis.api_file("b").read_text()
    site.requests.clear()
    assert cli.main(["run", "b"]) == 0
    assert all(r.headers["Authorization"] == f"Bearer {KEY}" for r in site.requests)


def test_key_in_skips_the_search(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setenv("MY_KEY", KEY)
    site.route = keyed("query", "token")
    assert cli.main(["save", "t", site.url(), "--key-env", "MY_KEY", "--key-in", "query:token"]) == 0
    out = capsys.readouterr().out
    assert "Found where" not in out and "query parameter token" in out
    assert all("token=" in r.raw for r in site.requests) and len(site.requests) <= 3  # pages + 1, no search
    assert apis.load("t").key_placement == keys.Placement("query", "token")


@pytest.mark.parametrize("bad", ["Authorization", "cookie:x", "header:", "header:bad name", KEY])
def test_bad_key_in(cfg_ready, bad, capsys):
    assert cli.main(["probe", "http://127.0.0.1:1/", "--key-in", bad]) == 2
    err = capsys.readouterr().err
    assert "--key-in" in err and KEY not in err


def test_key_env_must_be_a_name_and_must_be_set(cfg_ready, monkeypatch, capsys):
    assert cli.main(["probe", "http://127.0.0.1:1/", "--key-env", "NOT_SET_ANYWHERE"]) == 2
    assert "not set" in capsys.readouterr().err
    assert cli.main(["probe", "http://127.0.0.1:1/", "--key-env", "has space"]) == 2
    assert cli.main(["probe", "http://127.0.0.1:1/", "--key-env", "sk_live_" + "a1" * 20]) == 2
    err = capsys.readouterr().err
    assert "a1a1" not in err and "NAME of an environment variable" in err


def test_key_that_is_not_needed_is_not_stored(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    monkeypatch.setenv("MY_KEY", KEY)
    site.route = paged([item(1)], per_page=5)
    assert cli.main(["save", "open", site.url(), "--key-env", "MY_KEY"]) == 0
    assert "answered without a key" in capsys.readouterr().out
    assert fake_keyring.store == {} and "key_in" not in apis.api_file("open").read_text()


def test_wrong_key_is_reported_not_saved(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setenv("MY_KEY", "wrong-key-value")
    site.route = keyed("header", "X-API-Key")
    assert cli.main(["save", "w", site.url(), "--key-env", "MY_KEY"]) == 1
    err = capsys.readouterr().err
    assert "all 9 places" in err and "wrong-key-value" not in err and apis.names() == []


# ---------- keychain and the fallback ----------


def test_backend_is_reported_in_plain_words():
    b = keys.backend()
    assert b.usable and "FakeKeyring" in b.name


def test_no_keychain_falls_back_to_the_variable(cfg_ready, site, terminal, tmp_path, capsys):
    keyring.set_keyring(fail.Keyring())
    terminal[1].append(KEY)
    site.route = keyed("header", "X-API-Key")
    assert not keys.backend().usable and "fail" in keys.backend().name
    assert cli.main(["save", "k", site.url()]) == 0
    out = capsys.readouterr().out
    assert "NOT stored anywhere" in out and "No system keychain works on this machine" in out
    assert "LAKEPULL_KEY_127_0_0_1" in out and "never writes a key to a plain file" in out
    assert cli.main(["run", "k"]) == 1  # nothing stored, nothing in the environment
    err = capsys.readouterr().err
    assert "no system keychain works here" in err and "LAKEPULL_KEY_K" in err
    assert_no_key_anywhere(tmp_path)


def test_environment_variable_is_used_and_beats_the_keychain(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    site.route = keyed("header", "X-API-Key")
    monkeypatch.setenv("MY_KEY", KEY)
    cli.main(["save", "k", site.url(), "--key-env", "MY_KEY"])
    fake_keyring.store[("lakepull", HOST)] = "stale-value-in-keychain"
    monkeypatch.setenv("LAKEPULL_KEY_K", KEY)
    assert cli.main(["run", "k"]) == 0
    assert keys.get("k").source == "environment variable LAKEPULL_KEY_K"


# ---------- the key commands ----------


def test_key_set_test_remove(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url(), [("X-API-Key", "placeholder")])  # saved earlier without its key
    assert cli.main(["run", "k"]) == 1 and "lakepull key set k" in capsys.readouterr().err
    site.route = keyed("header", "X-API-Key")
    monkeypatch.setenv("MY_KEY", KEY)
    site.requests.clear()
    assert cli.main(["key", "set", "k", "--key-env", "MY_KEY"]) == 0
    assert "The key goes in the header X-API-Key" in capsys.readouterr().out and site.requests == []  # one secret name: no search
    assert fake_keyring.store == {("lakepull", HOST): KEY}
    assert cli.main(["run", "k"]) == 0
    capsys.readouterr()
    assert cli.main(["key", "test", "k"]) == 0
    assert "The key works" in capsys.readouterr().out
    fake_keyring.store[("lakepull", HOST)] = "revoked-key-value"
    assert cli.main(["key", "test", "k"]) == 1
    assert "refused the key (401)" in capsys.readouterr().out
    assert cli.main(["key", "remove", "k"]) == 0
    assert "Removed the key" in capsys.readouterr().out and fake_keyring.store == {}
    assert cli.main(["run", "k"]) == 1


def test_key_set_searches_when_nothing_says_where(cfg_ready, site, monkeypatch, capsys):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url())  # saved without a key; the API changed its mind later
    site.route = keyed("query", "appid")
    monkeypatch.setenv("MY_KEY", KEY)
    assert cli.main(["key", "set", "k", "--key-env", "MY_KEY"]) == 0
    assert "query parameter appid (attempt 7 of 9)" in capsys.readouterr().out
    assert apis.load("k").key_placement.text == "query:appid"


def test_key_set_prompts_hidden_and_needs_a_saved_api(cfg_ready, site, terminal, fake_keyring, capsys):
    assert cli.main(["key", "set", "ghost"]) == 1 and "no saved API named 'ghost'" in capsys.readouterr().err
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url(), [("X-API-Key", "placeholder")])
    terminal[1].append(KEY)
    assert cli.main(["key", "set", "k"]) == 0
    assert "hidden" in terminal[0][0] and fake_keyring.store[("lakepull", HOST)] == KEY
    terminal[1].append("")
    assert cli.main(["key", "set", "k"]) == 1 and "no key entered" in capsys.readouterr().err


def test_key_set_without_terminal_explains(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_is_interactive", lambda: False)
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url())
    assert cli.main(["key", "set", "k"]) == 1
    assert "--key-env MY_KEY" in capsys.readouterr().err


def test_key_set_with_no_keychain_prints_how_to_use_the_variable(cfg_ready, site, monkeypatch, tmp_path, capsys):
    keyring.set_keyring(fail.Keyring())
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url(), [("X-API-Key", "placeholder")])
    monkeypatch.setenv("MY_KEY", KEY)
    capsys.readouterr()
    assert cli.main(["key", "set", "k", "--key-env", "MY_KEY"]) == 0
    out = capsys.readouterr().out
    assert "No system keychain works on this machine" in out and "export LAKEPULL_KEY_127_0_0_1=your-key" in out and KEY not in out
    assert_no_key_anywhere(tmp_path)


def test_key_test_on_an_api_without_a_key(cfg_ready, site, capsys):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "open", site.url())
    assert cli.main(["key", "test", "open"]) == 1 and "does not use a key" in capsys.readouterr().err


def test_remove_api_also_removes_its_key(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    monkeypatch.setenv("MY_KEY", KEY)
    site.route = keyed("header", "X-API-Key")
    cli.main(["save", "k", site.url(), "--key-env", "MY_KEY", "--key-in", "header:X-API-Key"])
    assert fake_keyring.store
    monkeypatch.setattr(cli, "_confirm", lambda q: False)
    assert cli.main(["remove", "k"]) == 0
    assert fake_keyring.store == {}


def test_show_says_where_the_key_is_without_revealing_it(cfg_ready, site, monkeypatch, capsys):
    monkeypatch.setenv("MY_KEY", KEY)
    site.route = keyed("header", "X-API-Key")
    cli.main(["save", "k", site.url(), "--key-env", "MY_KEY"])
    capsys.readouterr()
    cli.main(["show", "k"])
    out = capsys.readouterr().out
    assert "goes in header X-API-Key; found in the system keychain" in out and KEY not in out


# ---------- no key in any file or output ----------


@pytest.mark.parametrize("place,name", [("header", "Authorization"), ("header", "X-API-Key"), ("query", "api_key"), ("query", "appid"), ("query", "my_own_name")])
def test_key_is_in_no_file_report_snippet_or_output(cfg_ready, site, monkeypatch, tmp_path, capsys, place, name):
    monkeypatch.setenv("MY_KEY", KEY)
    prefix = "Bearer " if name == "Authorization" else ""
    site.route = keyed(place, name, prefix)
    assert cli.main(["save", "k", site.url(), "--key-env", "MY_KEY", "--key-in", f"{place}:{name}"]) == 0
    assert cli.main(["run", "k", "--pages", "2"]) == 0
    assert cli.main(["probe", site.url(), "--key-env", "MY_KEY", "--key-in", f"{place}:{name}", "--json"]) == 0
    assert cli.main(["show", "k"]) == 0
    out = capsys.readouterr()
    assert KEY not in out.out + out.err
    assert_no_key_anywhere(tmp_path)
    report = next((cfg_ready.data_dir / "reports" / "k").glob("*.md")).read_text()
    assert "LAKEPULL_KEY_K" in report and "export LAKEPULL_KEY_K=" in report  # the snippets say how to set it


def test_snippets_read_the_variable_and_keep_the_bearer_prefix(site):
    site.route = keyed("header", "Authorization", "Bearer ")
    key = keys.Key(keys.Placement("header", "Authorization", "Bearer "), KEY, "LAKEPULL_KEY_NASA")
    snips = probe.probe(site.url(), key=key).snippets
    assert 'Authorization: Bearer $LAKEPULL_KEY_NASA' in snips["curl"]
    assert '"Bearer " + os.environ["LAKEPULL_KEY_NASA"]' in snips["python"]
    assert '"Bearer " + process.env["LAKEPULL_KEY_NASA"]' in snips["javascript"]
    assert KEY not in "".join(snips.values())


def test_errors_during_run_never_show_a_query_key(cfg_ready, site, monkeypatch):
    site.route = keyed("query", "my_own_name")
    monkeypatch.setenv("LAKEPULL_KEY_K", KEY)
    engine.save_api(cfg_ready, "k", site.url(), key=keys.Key(keys.Placement("query", "my_own_name"), KEY, "LAKEPULL_KEY_K"))
    site.route = lambda req: Resp({}, status=500)
    quick = dataclasses.replace(cfg_ready, max_retries=0)  # default retries sleep ~3 s of backoff each
    with pytest.raises(LakepullError) as err:
        engine.run_api(quick, "k")
    assert KEY not in str(err.value)
    site.close()
    with pytest.raises(LakepullError) as err:
        engine.run_api(quick, "k")
    assert KEY not in str(err.value) and "failed" in str(err.value)


def test_a_rejected_key_message_names_the_commands(cfg_ready, site, monkeypatch):
    site.route = keyed("header", "X-API-Key")
    monkeypatch.setenv("LAKEPULL_KEY_K", KEY)
    engine.save_api(cfg_ready, "k", site.url(), key=keys.Key(keys.Placement("header", "X-API-Key"), KEY, "LAKEPULL_KEY_K"))
    monkeypatch.setenv("LAKEPULL_KEY_K", "now-wrong-value")
    with pytest.raises(LakepullError, match=r"refused the key \(401\).*key test k.*key set k"):
        engine.run_api(cfg_ready, "k")


def test_key_is_not_sent_to_another_website(cfg_ready, site, monkeypatch):
    other = type(site)()
    try:
        other.route = lambda req: Resp([{"id": 1}])
        site.route = keyed("header", "X-API-Key")
        monkeypatch.setenv("LAKEPULL_KEY_K", KEY)
        engine.save_api(cfg_ready, "k", site.url(), key=keys.Key(keys.Placement("header", "X-API-Key"), KEY, "LAKEPULL_KEY_K"))
        site.route = lambda req: Resp({}, status=302, headers={"Location": other.url("/x")})
        with pytest.raises(LakepullError, match="redirected to another website"):
            engine.run_api(cfg_ready, "k")
        assert other.requests == []
    finally:
        other.close()




def test_api_key_with_a_hyphen_is_masked_by_name():
    from lakepull.redact import looks_secret_name, mask_url

    assert looks_secret_name("api-key") and looks_secret_name("API-KEY")
    assert "short" not in mask_url("https://x.test/r?api-key=short&format=json") and "format=json" in mask_url("https://x.test/r?api-key=short&format=json")
