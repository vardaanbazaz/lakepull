"""400 that asks for a key, dropped vs slow connections, record_hash hidden, missing-value words, day-first dates, --match."""

import dataclasses
import socket
import threading
from datetime import datetime

import duckdb
import pytest
import requests
import urllib3

from lakepull import apis, cli, engine, http, keys, load, probe
from lakepull.errors import LakepullError
from lakepull.schema import coerce, infer_type
from lakepull.transform import transform
from conftest import Resp, item, paged
from test_keys import ASK, KEY, terminal  # noqa: F401 - terminal is a fixture


# ---------- 1. a 400 that says a key is missing ----------


def gate_400(req):
    return paged([item(1), item(2)], per_page=5)(req) if req.query.get("api-key") == KEY else Resp({"error": "Authorization field missing"}, status=400)


@pytest.mark.parametrize("body", ["Authorization field missing", "Authorisation required", "api-key not provided", "Invalid token", "Unauthorized", "missing key"])
def test_400_naming_a_key_is_needs_a_key(site, body):
    site.route = lambda req: Resp({"error": body}, status=400)
    r = probe.probe(site.url(), timeout=3)
    assert r.outcome == "auth" and "needs a key" in r.verdict and r.auth["needed"] == "yes"


@pytest.mark.parametrize("body", [{"error": "limit must be below 100"}, "Bad Request", {"message": "invalid date"}])
def test_other_400_is_still_a_plain_rejection(site, body):
    site.route = lambda req: Resp(body, status=400)
    assert probe.probe(site.url(), timeout=3).outcome == "http_error"


def test_save_on_a_400_asks_for_the_key_with_the_hidden_prompt(cfg_ready, site, terminal, fake_keyring, capsys):
    asked, answers = terminal
    answers.append(KEY)
    site.route = gate_400
    assert cli.main(["save", "k", site.url()]) == 0
    out = capsys.readouterr().out
    assert asked == [ASK + "\n> "] and "Found where the key goes: query parameter api-key" in out
    assert apis.load("k").auth["key_in"] == "query:api-key" and KEY not in out


def test_run_on_a_400_that_wants_a_key_says_so(cfg_ready, site):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url())
    site.route = gate_400
    with pytest.raises(LakepullError, match=r"refused access \(400\).*needs a key.*lakepull key set k|refused access \(400\).*probably needs a key"):
        engine.run_api(cfg_ready, "k")


# ---------- 2. dropped connection vs slow answer ----------


@pytest.fixture
def hangs_up():
    """A server that accepts the connection and closes it without a word."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    stop = threading.Event()

    def loop():
        srv.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            conn.close()

    threading.Thread(target=loop, daemon=True).start()
    yield f"http://127.0.0.1:{srv.getsockname()[1]}/items"
    stop.set()
    srv.close()


def test_classify_tells_drop_slow_refused_apart():
    reset = requests.exceptions.ConnectionError(urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError(104, "reset")))
    assert http.classify(reset) == "dropped"
    assert http.classify(requests.exceptions.ChunkedEncodingError("cut")) == "dropped"
    assert http.classify(requests.exceptions.ReadTimeout()) == "timeout"
    assert http.classify(requests.exceptions.ConnectionError(ConnectionRefusedError(111, "refused"))) == "connection"
    assert "dropped the connection" in http.net_words(reset, "x.test") and "in time" not in http.net_words(reset, "x.test")
    assert "did not answer in time" in http.net_words(requests.exceptions.ReadTimeout(), "x.test")


def test_probe_a_dropped_connection_is_not_a_timeout(hangs_up):
    r = probe.probe(hangs_up, timeout=3)
    assert r.outcome == "dropped" and not r.ok
    assert "dropped" in r.verdict and "did not answer in time" not in r.verdict and "second time" not in r.verdict
    assert r.retried is False  # only a timeout is retried


def test_run_a_dropped_connection_and_a_slow_answer_read_differently(cfg_ready, site, hangs_up):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "k", site.url())
    api = apis.load("k")
    api.url = hangs_up
    apis.write(api)
    quick = dataclasses.replace(cfg_ready, max_retries=0, timeout=3)
    with pytest.raises(LakepullError) as err:
        engine.run_api(quick, "k")
    assert "dropped the connection" in str(err.value) and "in time" not in str(err.value)
    api.url = site.url()
    apis.write(api)
    site.route = lambda req: Resp([item(1)], delay=1.0)
    with pytest.raises(LakepullError) as err:
        engine.run_api(dataclasses.replace(cfg_ready, max_retries=0, timeout=0.2), "k")
    assert "did not answer in time" in str(err.value) and "dropped" not in str(err.value)


# ---------- 3. data hides record_hash ----------


def test_data_hides_record_hash_unless_all_columns(cfg_ready, site, capsys):
    site.route = paged([{"fact": "a"}, {"fact": "b"}], per_page=5)
    assert cli.main(["save", "f", site.url()]) == 0 and cli.main(["run", "f"]) == 0
    capsys.readouterr()
    assert cli.main(["data", "f"]) == 0
    out = capsys.readouterr().out
    assert "record_hash" not in out.split("(hidden")[0] and "hidden column: record_hash" in out and "--all-columns" in out
    assert cli.main(["data", "f", "--all-columns"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("record_hash") and "hidden column" not in out


def test_data_without_a_hash_column_has_nothing_to_hide(cfg_ready, site, capsys):
    site.route = paged([item(1)], per_page=5)
    cli.main(["save", "t", site.url()]) and None
    cli.main(["run", "t"])
    capsys.readouterr()
    cli.main(["data", "t"])
    assert "hidden column" not in capsys.readouterr().out


# ---------- 4. missing-value words ----------

WORDS = ["NA", "N/A", "n/a", "-", "--", "null", "None", "", "  ", None]


def test_missing_words_do_not_stop_a_column_being_numeric():
    values = ["19", *WORDS, "52"]
    assert infer_type(values) == "BIGINT"
    assert infer_type(["1.5", "NA", "2"]) == "DOUBLE" and infer_type([4, "NA", 5]) == "BIGINT" and infer_type([True, "n/a", False]) == "BOOLEAN"
    assert [coerce(w, "BIGINT") for w in WORDS] == [None] * len(WORDS)
    assert coerce("NA", "DOUBLE") is None and coerce("--", "BOOLEAN") is None and coerce("null", "TIMESTAMP") is None


def test_text_columns_keep_the_words_and_codes_stay_text():
    assert coerce("NA", "VARCHAR") == "NA" and infer_type(["NA", "NA"]) == "VARCHAR"  # "NA" can be a real code (Namibia)
    assert infer_type(["007", "12"]) == "VARCHAR" and infer_type(["12345678901234567890"]) == "VARCHAR"
    assert infer_type(["a", "1"]) == "VARCHAR" and infer_type(["NA", "None"]) == "VARCHAR"


def test_numbers_written_as_text_load_as_numbers(cfg_ready):
    recs = [{"id": "a", "avg": "21"}, {"id": "b", "avg": "NA"}, {"id": "c", "avg": "43"}]
    t = transform(recs, "id", {})
    assert {c.name: c.sql_type for c in t.columns}["avg"] == "BIGINT" and [r[1] for r in t.rows] == [21, None, 43]
    assert t.widened == {}


# ---------- 5. day-first dates ----------


def types(recs, existing=None):
    t = transform(recs, "id", existing or {})
    return {c.name: c.sql_type for c in t.columns}, t


def test_day_above_12_makes_a_timestamp():
    recs = [{"id": "a", "d": "04-12-2026 14:00:00"}, {"id": "b", "d": "13-02-2026 09:30:00"}]
    ty, t = types(recs)
    assert ty["d"] == "TIMESTAMP" and t.notes == []
    assert t.rows[0][1] == datetime(2026, 12, 4, 14, 0) and t.rows[1][1] == datetime(2026, 2, 13, 9, 30)


def test_slashes_and_missing_time_and_minutes_only():
    recs = [{"id": "a", "d": "31/01/2026"}, {"id": "b", "d": "01/02/2026 7:05"}, {"id": "c", "d": "NA"}]
    ty, t = types(recs)
    assert ty["d"] == "TIMESTAMP" and [r[1] for r in t.rows] == [datetime(2026, 1, 31), datetime(2026, 2, 1, 7, 5), None]


def test_ambiguous_dates_stay_text_with_a_note():
    ty, t = types([{"id": "a", "d": "04-12-2026 14:00:00"}, {"id": "b", "d": "05-11-2026 14:00:00"}])
    assert ty["d"] == "VARCHAR" and len(t.notes) == 1
    assert "Column d" in t.notes[0] and "day-first or month-first" in t.notes[0] and "--pages" in t.notes[0]
    assert [r[1] for r in t.rows] == ["04-12-2026 14:00:00", "05-11-2026 14:00:00"]


def test_another_date_column_proves_the_order():
    recs = [{"id": "a", "made": "04-12-2026", "seen": "20-12-2026"}, {"id": "b", "made": "05-11-2026", "seen": "05-01-2026"}]
    ty, t = types(recs)
    assert ty["made"] == "TIMESTAMP" and ty["seen"] == "TIMESTAMP" and t.notes == []
    assert t.rows[0][1] == datetime(2026, 12, 4)


def test_existing_timestamp_column_proves_the_order_for_new_ones():
    ty, t = types([{"id": "a", "d": "04-12-2026", "e": "05-11-2026"}], {"id": "VARCHAR", "d": "TIMESTAMP"})
    assert ty["d"] == "TIMESTAMP" and ty["e"] == "TIMESTAMP"


def test_month_first_and_mixed_and_impossible_dates_stay_text():
    for d2, word in [("12-25-2026", "month first"), ("25-12-2026", "some are day-first and some month-first"), ("31-02-2026", "not valid day-first dates")]:
        first = "12-25-2026" if d2 == "25-12-2026" else "13-01-2026" if d2 == "31-02-2026" else "01-02-2026"
        ty, t = types([{"id": "a", "d": first}, {"id": "b", "d": d2}])
        assert ty["d"] == "VARCHAR" and word in t.notes[0], (d2, t.notes)


def test_a_date_that_stops_fitting_widens_to_text_without_losing_it():
    ty, t = types([{"id": "a", "d": "bad"}], {"id": "VARCHAR", "d": "TIMESTAMP"})
    assert ty["d"] == "VARCHAR" and "d" in t.widened and t.rows[0][1] == "bad"


def test_run_end_to_end_timestamp_column_and_note(cfg_ready, site):
    recs = [{"id": "a", "when": "04-12-2026 14:00:00", "also": "04-12-2026"}, {"id": "b", "when": "13-12-2026 01:00:00", "also": "05-11-2026"}]
    site.route = paged(recs, per_page=5)
    engine.save_api(cfg_ready, "d", site.url())
    r = engine.run_api(cfg_ready, "d")
    assert r.notes == []  # "when" has a day above 12, so "also" is read day-first too
    info = load.inspect(cfg_ready.db_path, "d")
    assert info.columns["when"] == "TIMESTAMP" and info.columns["also"] == "TIMESTAMP"
    assert {f["name"]: f["type"] for f in apis.load("d").fields}["when"] == "TIMESTAMP"
    again = engine.run_api(cfg_ready, "d")
    assert (again.new, again.updated) == (0, 2)  # the table keeps its types
    site.route = paged([{"id": "a", "when": "garbage"}], per_page=5)
    assert "when" in engine.run_api(cfg_ready, "d").widened  # a value that is no date: column becomes text, nothing lost


def test_run_ambiguous_dates_say_why_in_a_note(cfg_ready, site, capsys):
    site.route = paged([{"id": "a", "amb": "04-12-2026"}, {"id": "b", "amb": "05-11-2026"}], per_page=5)
    engine.save_api(cfg_ready, "d", site.url())
    assert cli.main(["run", "d"]) == 0
    assert "Column amb looks like dates" in capsys.readouterr().out
    assert load.inspect(cfg_ready.db_path, "d").columns["amb"] == "VARCHAR"


# ---------- 6. save --match ----------

AIR = [
    {"station": "S1", "pollutant_id": "PM2.5", "last_update": "04-12-2026 14:00:00", "avg_value": "40", "id_like": "x"},
    {"station": "S1", "pollutant_id": "OZONE", "last_update": "04-12-2026 14:00:00", "avg_value": "NA", "id_like": "x"},
    {"station": "S2", "pollutant_id": "PM2.5", "last_update": "13-12-2026 14:00:00", "avg_value": "60", "id_like": "x"},
]
MATCH = "station,pollutant_id,last_update"


def table(cfg, sql="SELECT station, pollutant_id, avg_value FROM air ORDER BY 1, 2"):
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_match_makes_a_composite_key_instead_of_record_hash(cfg_ready, site, capsys):
    site.route = paged(AIR, per_page=5)
    assert cli.main(["save", "air", site.url(), "--match", MATCH]) == 0
    assert apis.load("air").match == ["station", "pollutant_id", "last_update"] and apis.load("air").primary_key is None
    assert cli.main(["run", "air"]) == 0
    out = capsys.readouterr().out
    assert "matched on: station, pollutant_id, last_update" in out and "hash" not in out and "3 new, 0 updated" in out
    info = load.inspect(cfg_ready.db_path, "air")
    assert info.keys == ("station", "pollutant_id", "last_update") and info.key is None and "record_hash" not in info.columns
    assert info.columns["last_update"] == "TIMESTAMP" and info.columns["avg_value"] == "BIGINT"
    assert table(cfg_ready) == [("S1", "OZONE", None), ("S1", "PM2.5", 40), ("S2", "PM2.5", 60)]


def test_same_match_updates_the_row_any_difference_in_a_match_field_adds_one(cfg_ready, site):
    site.route = paged(AIR, per_page=5)
    engine.save_api(cfg_ready, "air", site.url(), match=MATCH.split(","))
    engine.run_api(cfg_ready, "air")
    changed = [{**AIR[0], "avg_value": "41"}, {**AIR[1], "last_update": "05-12-2026 14:00:00"}]
    site.route = paged(changed, per_page=5)
    r = engine.run_api(cfg_ready, "air")
    assert (r.new, r.updated) == (1, 1)
    assert len(table(cfg_ready)) == 4 and ("S1", "PM2.5", 41) in table(cfg_ready)


def test_a_record_with_an_empty_match_field_is_skipped_and_said(cfg_ready, site, capsys):
    site.route = paged([*AIR, {**AIR[0], "pollutant_id": None}, {**AIR[0], "station": "NA", "pollutant_id": "CO"}], per_page=9)
    cli.main(["save", "air", site.url(), "--match", MATCH])
    capsys.readouterr()
    cli.main(["run", "air"])
    c = capsys.readouterr()
    assert "1 record had an empty value in at least one match field (station, pollutant_id, last_update) and was skipped" in c.err
    assert len(table(cfg_ready)) == 4  # "NA" is kept in a text key column


def test_duplicates_inside_a_batch_keep_the_last(cfg_ready, site, capsys):
    site.route = paged([AIR[0], {**AIR[0], "avg_value": "99"}], per_page=5)
    cli.main(["save", "air", site.url(), "--match", MATCH])
    capsys.readouterr()
    cli.main(["run", "air"])
    assert "repeated a match (station, pollutant_id, last_update)" in capsys.readouterr().err
    assert table(cfg_ready) == [("S1", "PM2.5", 99)]


def test_match_with_an_unknown_field_is_refused_with_the_real_names(cfg_ready, site):
    site.route = paged(AIR, per_page=5)
    with pytest.raises(LakepullError, match=r"--match field 'nope' is not a field.*Its fields are: station, pollutant_id"):
        engine.save_api(cfg_ready, "air", site.url(), match=["station", "nope"])
    with pytest.raises(LakepullError, match="named twice"):
        engine.save_api(cfg_ready, "air", site.url(), match=["station", "station"])
    assert not apis.exists("air")


def test_empty_match_is_a_usage_error(cfg_ready, site, capsys):
    site.route = paged(AIR, per_page=5)
    assert cli.main(["save", "air", site.url(), "--match", " , "]) == 2


def test_show_explains_the_match_in_plain_words(cfg_ready, site, capsys):
    site.route = paged(AIR, per_page=5)
    cli.main(["save", "air", site.url(), "--match", MATCH])
    capsys.readouterr()
    cli.main(["show", "air"])
    out = capsys.readouterr().out
    assert "station, pollutant_id, last_update (the --match fields). Two records are the same record when ALL of these have the same values" in out


def test_replace_with_match_works_before_the_first_run_and_conflicts_after(cfg_ready, site):
    site.route = paged(AIR, per_page=5)
    engine.save_api(cfg_ready, "air", site.url())
    engine.save_api(cfg_ready, "air", site.url(), replace=True, match=MATCH.split(","))  # no table yet: fine
    engine.run_api(cfg_ready, "air")
    engine.save_api(cfg_ready, "air", site.url(), replace=True, match=MATCH.split(","))  # same match as the table: fine
    with pytest.raises(LakepullError, match=r"matched on station, pollutant_id, last_update.*cannot be changed.*lakepull remove air"):
        engine.save_api(cfg_ready, "air", site.url(), replace=True, match=["station"])
    assert apis.load("air").match == ["station", "pollutant_id", "last_update"]  # nothing was overwritten


def test_match_on_a_table_that_was_matched_by_hash_is_refused(cfg_ready, site):
    site.route = paged([{"a": "x", "b": "y"}], per_page=5)
    engine.save_api(cfg_ready, "h", site.url())
    engine.run_api(cfg_ready, "h")
    with pytest.raises(LakepullError, match="matched on a hash of the whole record"):
        engine.save_api(cfg_ready, "h", site.url(), replace=True, match=["a", "b"])


def test_match_names_can_be_written_like_the_api_writes_them(cfg_ready, site):
    site.route = paged([{"Station Name": "S", "Pollutant-ID": "x", "v": 1}], per_page=5)
    r = engine.save_api(cfg_ready, "n", site.url(), match=["Station Name", "Pollutant-ID"])
    assert r.api.match == ["station_name", "pollutant_id"]
