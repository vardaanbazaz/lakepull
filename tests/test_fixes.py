"""Shared keys per host, nested records, an error inside a 200 answer, and singular/plural wording."""

import pytest

from lakepull import analyze, apis, cli, engine, keys, probe, report
from lakepull.text import plural
from conftest import Resp, item, paged
from test_keys import HOST, KEY, keyed, terminal  # noqa: F401 - terminal is a fixture

PIN_OK = [{"Message": "Number of pincode(s) found:2", "Status": "Success", "PostOffice": [{"Name": f"Office {i}", "Description": None, "BranchType": "Sub Post Office", "DeliveryStatus": "Delivery", "Circle": "J&K", "District": "Jammu", "Division": "Jammu", "Region": "Jammu", "Block": "Jammu", "State": "Jammu & Kashmir", "Country": "India", "Pincode": "180001"} for i in (1, 2)]}]
PIN_NONE = [{"Message": "No records found", "Status": "Error", "PostOffice": None}]


def with_key(cfg, name, site, path):
    engine.save_api(cfg, name, site.url(path), key=keys.Key(keys.Placement("header", "X-API-Key"), KEY, keys.env_var(name)))


# ---------- 1. one key per host ----------


def test_second_api_on_same_host_reuses_the_key_without_asking(cfg_ready, site, terminal, fake_keyring, capsys):  # noqa: F811
    site.route = keyed("header", "X-API-Key")
    with_key(cfg_ready, "a", site, "/a")
    assert fake_keyring.store == {("lakepull", HOST): KEY}
    capsys.readouterr()
    assert cli.main(["save", "b", site.url("/b")]) == 0
    out = capsys.readouterr().out
    assert terminal[0] == [] and f"Using your saved key for {HOST}." in out  # nothing typed
    assert apis.load("b").key_placement.text == "header:X-API-Key"  # where it goes is still per API
    assert fake_keyring.store == {("lakepull", HOST): KEY}
    assert cli.main(["run", "b"]) == 0
    assert f"Using your saved key for {HOST}." in capsys.readouterr().out


def test_key_commands_accept_a_host_or_an_api_name(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    site.route = keyed("header", "X-API-Key")
    with_key(cfg_ready, "a", site, "/a")
    with_key(cfg_ready, "b", site, "/b")
    capsys.readouterr()
    assert cli.main(["key", "test", HOST]) == 0
    out = capsys.readouterr().out
    assert "The key works" in out and f"Using your saved key for {HOST}." in out
    monkeypatch.setenv("NEW", "other-key-value-99")
    assert cli.main(["key", "set", HOST, "--key-env", "NEW"]) == 0
    assert "a, b" in capsys.readouterr().out and fake_keyring.store == {("lakepull", HOST): "other-key-value-99"}
    assert cli.main(["key", "test", "a"]) == 1  # one key for both: the server now refuses it
    capsys.readouterr()
    assert cli.main(["key", "remove", HOST]) == 0
    assert fake_keyring.store == {}
    assert cli.main(["key", "test", HOST]) == 1  # no key stored any more
    assert cli.main(["key", "set", "no-such-thing"]) == 1


def test_old_per_api_key_still_works_and_moves_to_the_host(cfg_ready, site, fake_keyring, capsys):
    site.route = keyed("header", "X-API-Key")
    with_key(cfg_ready, "a", site, "/a")
    fake_keyring.store.clear()
    fake_keyring.store[("lakepull", "a")] = KEY  # how version 3b kept it
    assert cli.main(["run", "a"]) == 0
    assert fake_keyring.store == {("lakepull", HOST): KEY}
    assert keys.get("a", HOST).shared


def test_an_old_key_that_differs_from_the_host_key_is_kept_for_its_api(fake_keyring):
    fake_keyring.store[("lakepull", HOST)] = "host-key-value-1"
    fake_keyring.store[("lakepull", "a")] = "own-key-value-2"
    found = keys.get("a", HOST)
    assert found.value == "own-key-value-2" and not found.shared and found.reuse_note == ""
    assert fake_keyring.store[("lakepull", "a")] == "own-key-value-2"
    assert keys.get("b", HOST).value == "host-key-value-1"


def test_removing_an_api_keeps_the_host_key_while_another_api_uses_it(cfg_ready, site, fake_keyring, monkeypatch, capsys):
    site.route = keyed("header", "X-API-Key")
    with_key(cfg_ready, "a", site, "/a")
    with_key(cfg_ready, "b", site, "/b")
    monkeypatch.setattr(cli, "_confirm", lambda *a, **k: False)
    assert cli.main(["remove", "a"]) == 0
    assert fake_keyring.store == {("lakepull", HOST): KEY} and f"kept the key stored for {HOST}: b still uses it" in capsys.readouterr().out
    assert cli.main(["remove", "b"]) == 0
    assert fake_keyring.store == {} and f"deleted the key stored for {HOST}" in capsys.readouterr().out


def test_host_environment_variable_works_for_every_api(cfg_ready, site, monkeypatch, fake_keyring, capsys):
    site.route = keyed("header", "X-API-Key")
    with_key(cfg_ready, "a", site, "/a")
    fake_keyring.store.clear()
    monkeypatch.setenv("LAKEPULL_KEY_127_0_0_1", KEY)
    assert cli.main(["run", "a"]) == 0
    assert "LAKEPULL_KEY_127_0_0_1" in keys.get("a", HOST).source


# ---------- 2. records inside a one-item list ----------


def test_find_records_unwraps_a_list_of_one_envelope():
    kind, path, recs, note = analyze.find_records(PIN_OK)
    assert (kind, path, len(recs)) == ("list", ["0", "PostOffice"], 2)
    assert "holding 1 object" in note and "2 items inside it at 'PostOffice'" in note
    assert analyze.dig(PIN_OK, path) == recs


def test_one_real_record_with_a_small_list_is_not_unwrapped():
    data = [{"id": 1, "name": "order", "lines": [{"sku": "a"}, {"sku": "b"}]}]
    assert analyze.find_records(data)[:2] == ("list", [])


def test_envelope_without_a_list_stays_one_record():
    assert analyze.find_records(PIN_NONE)[:3] == ("list", [], PIN_NONE)


def test_probe_uses_the_inner_list_and_says_so(site):
    site.route = lambda req: Resp(PIN_OK)
    r = probe.probe(site.url("/pincode/180001"), timeout=3)
    assert r.records["path"] == ["0", "PostOffice"] and r.records["count"] == 2
    assert any("holding 1 object" in n for n in r.notes)
    assert "Returns a list of 2 items." in r.verdict and r.answer_error == ""
    assert 'data[0]["PostOffice"]' in r.snippets["python"] and 'data[0]["PostOffice"]' in r.snippets["javascript"]


def test_save_and_run_follow_the_inner_list(cfg_ready, site, fake_keyring, capsys):
    site.route = lambda req: Resp(PIN_OK)
    assert cli.main(["save", "pins", site.url("/pincode/180001")]) == 0
    assert apis.load("pins").records_path == ["0", "PostOffice"]
    assert cli.main(["run", "pins"]) == 0
    assert "fetched 2 records from 1 page" in capsys.readouterr().out


# ---------- 3. an error inside a 200 answer ----------


def test_error_status_in_the_answer_is_a_verdict_warning(site):
    site.route = lambda req: Resp(PIN_NONE)
    r = probe.probe(site.url("/pincode/000000"), timeout=3)
    assert r.ok and r.answer_error == "HTTP said OK, but the answer says Error: No records found."
    assert r.verdict.startswith("Reached it, no key needed. Warning: HTTP said OK, but the answer says Error: No records found. Returns")
    assert "Works" not in r.verdict


@pytest.mark.parametrize(
    "data, expected",
    [
        ({"status": "error", "message": "bad token", "data": [1]}, "HTTP said OK, but the answer says error: bad token."),
        ({"success": False, "error": "nope"}, "HTTP said OK, but the answer says success is false: nope."),
        ({"Status": "Failed"}, "HTTP said OK, but the answer says Failed."),
        ({"status": "ok", "data": []}, ""),
        ({"status": 200}, ""),
        ({"success": True}, ""),
        ([{"id": 1}, {"id": 2}], ""),
    ],
)
def test_answer_error(data, expected):
    assert analyze.answer_error(data) == expected


# ---------- 4. 1 record, 2 records ----------


def test_plural():
    assert [plural(n, "record") for n in (0, 1, 2)] == ["0 records", "1 record", "2 records"]


def test_one_record_wording_in_reports_run_and_data(cfg_ready, site, capsys):
    site.route = paged([item(1)], per_page=5)
    assert cli.main(["save", "one", site.url()]) == 0
    assert cli.main(["run", "one"]) == 0
    out = capsys.readouterr().out
    assert "fetched 1 record from 1 page: 1 new, 0 updated; 1 row written" in out
    assert "1 records" not in out and "1 rows" not in out and "1 pages" not in out
    r = probe.probe(site.url(), timeout=3)
    text = report.to_terminal(r)
    assert "A list inside the answer, at 'data': 1 record on the first page." in text and "1 records" not in text
    assert cli.main(["data", "one"]) == 0 and "showing 1 of 1 row" in capsys.readouterr().out
