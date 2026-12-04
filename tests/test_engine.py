import json
from datetime import datetime

import duckdb
import pytest

from lakepull import apis, engine
from lakepull.errors import LakepullError
from conftest import Resp, item, paged


def saved(cfg, site, items, name="things", per_page=2, **kw):
    site.route = paged(items, per_page, **kw)
    return engine.save_api(cfg, name, site.url("/items"))


def table(cfg, sql):
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# ---------- save ----------


def test_save_records_what_the_probe_found(cfg_ready, site):
    res = saved(cfg_ready, site, [item(i) for i in range(1, 6)])
    api = apis.load("things")
    assert (api.records_path, api.primary_key) == (["data"], "id")
    assert api.pagination["style"] == "page" and api.pagination["confidence"] == "confirmed"
    cols = {f["name"]: f["type"] for f in api.fields}
    # one level flattened; deeper object and list become JSON text columns; no `address` column
    assert cols == {"id": "BIGINT", "name": "VARCHAR", "address_city": "VARCHAR", "address_geo": "VARCHAR", "tags": "VARCHAR"}
    assert res.path == apis.api_file("things") and res.report_path.is_file()
    assert engine.latest_report(cfg_ready, "things") == res.report_path


def test_save_twice_is_refused_and_keeps_the_first(cfg_ready, site):
    saved(cfg_ready, site, [item(1)])
    with pytest.raises(LakepullError, match=r"'things' is already saved.*--replace"):
        engine.save_api(cfg_ready, "things", site.url("/other"))
    assert apis.load("things").url.endswith("/items")


def test_failed_probe_writes_nothing_and_says_why(cfg_ready, site):
    site.route = lambda req: Resp({}, status=404)
    with pytest.raises(engine.NotSaved, match=r"Nothing saved for API 'gone'.*Not found") as err:
        engine.save_api(cfg_ready, "gone", site.url("/nope"))
    assert err.value.probe.outcome == "not_found" and apis.names() == []


def test_single_object_is_not_saved(cfg_ready, site):
    site.route = lambda req: Resp({"a": 1, "b": 2})
    with pytest.raises(engine.NotSaved, match="not a list of records"):
        engine.save_api(cfg_ready, "one", site.url())
    assert apis.names() == []


def test_primary_key_needs_an_always_filled_id(cfg_ready, site):
    saved(cfg_ready, site, [item(1), {**item(2), "id": None}], per_page=5)
    assert apis.load("things").primary_key is None


# ---------- run ----------


def test_run_with_primary_key_upserts_and_flattens(cfg_ready, site):
    saved(cfg_ready, site, [item(i) for i in range(1, 6)])
    r1 = engine.run_api(cfg_ready, "things", pages=2)
    assert (r1.fetched, r1.pages, r1.new, r1.updated, r1.key, r1.key_is_hash) == (4, 2, 4, 0, "id", False)
    r2 = engine.run_api(cfg_ready, "things", pages=3)
    assert (r2.fetched, r2.new, r2.updated) == (5, 1, 4)
    row = table(cfg_ready, "SELECT id, name, address_city, address_geo, tags FROM things WHERE id = 1")[0]
    assert row == (1, "Item 1", "c1", '{"lat":1}', '["a","b"]')
    assert table(cfg_ready, "SELECT count(*) FROM things") == [(5,)]


def test_run_without_primary_key_dedupes_on_record_hash(cfg_ready, site):
    facts = [{"fact": f"f{i}", "length": i} for i in range(1, 5)]
    saved(cfg_ready, site, facts)
    assert apis.load("things").primary_key is None
    r1 = engine.run_api(cfg_ready, "things", pages=2)
    assert (r1.key, r1.key_is_hash, r1.new, r1.updated) == ("record_hash", True, 4, 0)
    r2 = engine.run_api(cfg_ready, "things", pages=2)
    assert (r2.new, r2.updated) == (0, 4)
    site.route = paged([{"fact": "f1", "length": 99}, *facts[1:]])  # one record changed: a different hash
    r3 = engine.run_api(cfg_ready, "things", pages=2)
    assert (r3.new, r3.updated) == (1, 3)
    assert table(cfg_ready, "SELECT count(*) FROM things") == [(5,)]


def test_new_fields_add_columns_and_old_values_survive(cfg_ready, site):
    saved(cfg_ready, site, [item(1), item(2)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    site.route = paged([{"id": 2, "name": "B", "colour": "red"}, {"id": 3, "name": "C", "colour": "blue"}], per_page=5)
    r = engine.run_api(cfg_ready, "things", pages=1)
    assert r.added_columns == ["colour"]
    assert table(cfg_ready, "SELECT id, colour, address_city FROM things ORDER BY id") == [(1, None, "c1"), (2, "red", "c2"), (3, "blue", None)]
    # a field the API stops sending must not wipe what was stored
    site.route = paged([{"id": 3, "name": "C2"}], per_page=5)
    r = engine.run_api(cfg_ready, "things", pages=1)
    assert r.added_columns == []
    assert table(cfg_ready, "SELECT name, colour FROM things WHERE id = 3") == [("C2", "blue")]


def test_value_that_does_not_fit_changes_the_column_to_text_without_losing_anything(cfg_ready, site):
    saved(cfg_ready, site, [item(1, n=5)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    site.route = paged([item(2, n="many")], per_page=5)
    r = engine.run_api(cfg_ready, "things", pages=1)
    assert r.widened == {"n": ("BIGINT", "'many'")}
    assert table(cfg_ready, "SELECT id, n, typeof(n) FROM things ORDER BY id") == [(1, "5", "VARCHAR"), (2, "many", "VARCHAR")]
    assert {f["name"]: f["type"] for f in apis.load("things").fields}["n"] == "VARCHAR"
    r = engine.run_api(cfg_ready, "things", pages=1)  # now text: nothing more to change
    assert r.widened == {}


def test_key_value_that_does_not_fit_stops_the_run_and_writes_nothing(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    site.route = paged([item(2), {**item(3), "id": "abc"}], per_page=5)
    with pytest.raises(LakepullError, match=r"API 'things': the key column 'id' is BIGINT.*Nothing was written.*--replace"):
        engine.run_api(cfg_ready, "things", pages=1)
    assert table(cfg_ready, "SELECT count(*) FROM things") == [(1,)]


def test_run_adds_new_fields_to_the_saved_field_list(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    site.route = paged([item(1, colour="red")], per_page=5)
    r = engine.run_api(cfg_ready, "things", pages=1)
    assert r.new_fields == ["colour"]
    assert "colour" in [f["name"] for f in apis.load("things").fields]
    assert engine.run_api(cfg_ready, "things", pages=1).new_fields == []


def test_all_flag_fetches_every_page_pages_limits(cfg_ready, site):
    saved(cfg_ready, site, [item(i) for i in range(1, 8)])
    assert engine.run_api(cfg_ready, "things", pages=2).fetched == 4
    r = engine.run_api(cfg_ready, "things", all_pages=True)
    assert (r.fetched, r.pages) == (7, 4)  # three full pages, a short one, then an empty page ends it


def test_default_is_five_pages(cfg_ready, site):
    saved(cfg_ready, site, [item(i) for i in range(1, 30)], per_page=2)
    assert engine.run_api(cfg_ready, "things").pages == 5


def test_big_answer_is_refused_with_a_next_step(cfg_ready, site, monkeypatch):
    saved(cfg_ready, site, [item(1)], per_page=5)
    monkeypatch.setattr(engine.probe, "MAX_BYTES", 50)
    with pytest.raises(LakepullError, match=r"API 'things': the answer from .* larger than .*MB.*--replace"):
        engine.run_api(cfg_ready, "things", pages=1)


def test_records_without_the_key_are_reported(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    site.route = paged([item(2), {"name": "no id"}], per_page=5)
    r = engine.run_api(cfg_ready, "things", pages=1)
    assert (r.new, r.dropped_no_key) == (1, 1)


def test_pages_limit_and_stop_when_api_ignores_paging(cfg_ready, site):
    saved(cfg_ready, site, [item(i) for i in range(1, 5)])
    assert apis.load("things").pagination["style"] == "page"
    site.route = lambda req: Resp({"data": [item(1), item(2)]})  # same page whatever ?page says
    site.requests.clear()
    r = engine.run_api(cfg_ready, "things", pages=5)
    assert r.pages == 1 and len(site.requests) == 2 and any("nothing new" in n for n in r.notes)


def test_later_page_failure_keeps_earlier_pages_and_says_so(cfg_ready, site):
    saved(cfg_ready, site, [item(i) for i in range(1, 5)])
    base = site.route
    site.route = lambda req: Resp({}, status=404) if req.query.get("page") == "2" else base(req)
    r = engine.run_api(cfg_ready, "things", pages=3)
    assert (r.pages, r.new) == (1, 2)
    assert any("Stopped after page 1" in n and "404" in n for n in r.notes)


def test_first_page_failure_names_the_api_and_the_next_step(cfg_ready, site):
    saved(cfg_ready, site, [item(1)])
    site.route = lambda req: Resp({}, status=403)
    with pytest.raises(LakepullError, match=r"API 'things': the server refused access \(403\).*key"):
        engine.run_api(cfg_ready, "things", pages=1)
    site.route = lambda req: Resp("<html>", ctype="text/html")
    with pytest.raises(LakepullError, match=r"API 'things': the answer from .* is not valid JSON.*lakepull probe"):
        engine.run_api(cfg_ready, "things", pages=1)
    site.route = lambda req: Resp({"data": "gone"})
    with pytest.raises(LakepullError, match=r"API 'things': expected a list of records at 'data'"):
        engine.run_api(cfg_ready, "things", pages=1)


def test_api_that_needs_a_key_refuses_before_any_request(cfg_ready, site):
    site.route = paged([item(1)], per_page=5)
    engine.save_api(cfg_ready, "keyed", site.url(), [("X-API-Key", "abc")])
    site.requests.clear()
    with pytest.raises(LakepullError, match=r"API 'keyed': it needs a key.*lakepull key set keyed"):
        engine.run_api(cfg_ready, "keyed")
    assert site.requests == []


def test_unknown_api_lists_what_exists(cfg_ready, site):
    saved(cfg_ready, site, [item(1)])
    with pytest.raises(LakepullError, match=r"no saved API named 'nope'.*Saved APIs: things.*lakepull save nope"):
        engine.run_api(cfg_ready, "nope")


# ---------- list / show / data / query / export / remove ----------


def test_list_show_data(cfg_ready, site):
    assert engine.list_apis(cfg_ready) == []
    saved(cfg_ready, site, [item(i) for i in range(1, 5)])
    (s,) = engine.list_apis(cfg_ready)
    assert (s.name, s.rows, s.last_run) == ("things", None, None)
    engine.run_api(cfg_ready, "things", pages=2)
    (s,) = engine.list_apis(cfg_ready)
    assert s.rows == 4 and isinstance(s.last_run, datetime)
    shown = engine.show_api(cfg_ready, "things")
    assert shown.api.name == "things" and shown.report_path.is_file()
    out = engine.get_rows(cfg_ready, "things", limit=3)
    assert len(out.rows) == 3 and out.total == 4 and "address_city" in out.columns


def test_data_before_run_says_what_to_do(cfg_ready, site):
    saved(cfg_ready, site, [item(1)])
    with pytest.raises(LakepullError, match=r"API 'things' has no data yet.*lakepull run things"):
        engine.get_rows(cfg_ready, "things")


def test_query_reports_the_tables_it_used(cfg_ready, site):
    for n, ids in (("aa", [1, 2]), ("bb", [2, 3])):
        saved(cfg_ready, site, [item(i) for i in ids], name=n, per_page=5)
        engine.run_api(cfg_ready, n, pages=1)
    q = engine.run_query(cfg_ready, "SELECT count(*) AS n FROM aa JOIN bb USING (id)")
    assert q.tables == ["aa", "bb"] and q.rows == [(1,)]
    q = engine.run_query(cfg_ready, "WITH x AS (SELECT * FROM aa) SELECT count(*) FROM x")
    assert q.tables == ["aa"]
    assert engine.run_query(cfg_ready, "DESCRIBE bb").tables == ["bb"]  # not a SELECT: word search
    assert engine.run_query(cfg_ready, "SELECT 1").tables == []
    with pytest.raises(LakepullError, match="query failed"):
        engine.run_query(cfg_ready, "DROP TABLE aa")
    assert table(cfg_ready, "SELECT count(*) FROM aa") == [(2,)]


@pytest.mark.parametrize("fmt", ["csv", "json", "parquet"])
def test_export_three_formats(cfg_ready, site, tmp_path, fmt):
    saved(cfg_ready, site, [item(1), item(2)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    target = tmp_path / f"out.{fmt}"
    res = engine.export_api(cfg_ready, "things", fmt, target)
    assert res.path == target and res.rows == 2
    if fmt == "csv":
        lines = target.read_text().splitlines()
        assert lines[0].startswith("id,name,address_city") and len(lines) == 3
    elif fmt == "json":
        data = json.loads(target.read_text())
        assert sorted(d["id"] for d in data) == [1, 2] and {d["address_city"] for d in data} == {"c1", "c2"}
    else:
        assert duckdb.connect().execute("SELECT count(*) FROM read_parquet(?)", [str(target)]).fetchone() == (2,)
    with pytest.raises(LakepullError, match="will not overwrite"):
        engine.export_api(cfg_ready, "things", fmt, target)


def test_export_default_path_and_folder(cfg_ready, site, tmp_path):
    saved(cfg_ready, site, [item(1)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    default = engine.export_api(cfg_ready, "things", "csv").path
    assert default == cfg_ready.data_dir / "exports" / "things.csv"
    assert engine.export_api(cfg_ready, "things", "csv").path == default  # own folder: replaced
    assert engine.export_api(cfg_ready, "things", "json", tmp_path).path == tmp_path / "things.json"


def test_remove_keeps_or_deletes_data(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    fp = engine.footprint(cfg_ready, "things")
    assert fp.table_rows == 1 and fp.parquet_files == 1 and fp.report_dir and fp.settings
    engine.remove_api(cfg_ready, "things", delete_data=False)
    assert not apis.exists("things") and table(cfg_ready, "SELECT count(*) FROM things") == [(1,)]
    assert engine.footprint(cfg_ready, "things").table_rows == 1  # still removable though the settings are gone
    engine.remove_api(cfg_ready, "things", delete_data=True)
    fp = engine.footprint(cfg_ready, "things")
    assert (fp.table_rows, fp.parquet_dir, fp.report_dir, fp.settings) == (None, None, None, None)
    with pytest.raises(LakepullError, match="no saved API named 'things'"):
        engine.remove_api(cfg_ready, "things")


# ---------- built-in breweries ----------


LEGACY = """CREATE TABLE breweries (id VARCHAR PRIMARY KEY, name VARCHAR, brewery_type VARCHAR, address_1 VARCHAR,
  address_2 VARCHAR, address_3 VARCHAR, city VARCHAR, state_province VARCHAR, postal_code VARCHAR, country VARCHAR,
  longitude DOUBLE, latitude DOUBLE, phone VARCHAR, website_url VARCHAR, state VARCHAR, street VARCHAR, ingested_at TIMESTAMPTZ)"""


def brewery(i, **extra):
    return {"id": f"b{i}", "name": f"Brew {i}", "brewery_type": "micro", "city": "X", "longitude": "1.5", "latitude": None,
            "address_1": None, "address_2": None, "address_3": None, "state_province": "S", "postal_code": "1", "country": "US",
            "phone": None, "website_url": None, "state": "S", "street": None, **extra}


def test_breweries_is_saved_on_first_use_and_old_table_keeps_working(cfg_ready, site, monkeypatch):
    monkeypatch.setitem(engine.BUILTIN, "breweries", site.url("/v1/breweries"))
    con = duckdb.connect(str(cfg_ready.db_path))
    con.execute(LEGACY)
    con.execute("INSERT INTO breweries (id, name, longitude, ingested_at) VALUES ('b1', 'Old name', 2.5, now())")
    con.close()
    assert engine.unsaved_builtins() == ["breweries"] and apis.names() == []
    site.route = paged([brewery(1), brewery(2)], per_page=5, wrap=None)

    r = engine.run_api(cfg_ready, "breweries", pages=1)
    assert apis.exists("breweries") and any("built-in example" in n for n in r.notes)
    assert (r.key, r.new, r.updated, r.added_columns, r.widened) == ("id", 1, 1, [], {})
    assert table(cfg_ready, "SELECT id, name, longitude FROM breweries ORDER BY id") == [("b1", "Brew 1", 1.5), ("b2", "Brew 2", 1.5)]
    assert engine.unsaved_builtins() == []
    assert engine.get_rows(cfg_ready, "breweries", 1).total == 2


def test_breweries_table_is_readable_without_network_or_settings(cfg_ready, monkeypatch):
    monkeypatch.setitem(engine.BUILTIN, "breweries", "http://127.0.0.1:9/never")  # nothing listens here
    con = duckdb.connect(str(cfg_ready.db_path))
    con.execute(LEGACY)
    con.execute("INSERT INTO breweries (id, name) VALUES ('b1', 'Old')")
    con.close()
    assert engine.get_rows(cfg_ready, "breweries").total == 1
    with pytest.raises(LakepullError, match=r"API 'breweries' is a built-in example.*internet connection"):
        engine.run_api(cfg_ready, "breweries")


def test_breweries_does_not_exist_for_other_names(cfg_ready):
    with pytest.raises(LakepullError, match="no saved API named 'beers'"):
        engine.run_api(cfg_ready, "beers")


def test_data_and_export_are_ordered_by_load_time_then_key(cfg_ready, site, tmp_path):
    saved(cfg_ready, site, [item(3), item(1)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    site.route = paged([item(9), item(2)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    assert [r[0] for r in engine.get_rows(cfg_ready, "things", 10).rows] == [1, 3, 2, 9]
    assert [r[0] for r in engine.get_rows(cfg_ready, "things", 2).rows] == [1, 3]
    target = tmp_path / "o.json"
    engine.export_api(cfg_ready, "things", "json", target)
    assert [d["id"] for d in json.loads(target.read_text())] == [1, 3, 2, 9]


def test_replace_reprobes_overwrites_settings_and_keeps_the_table(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    engine.run_api(cfg_ready, "things", pages=1)
    site.route = paged([{"id": 1, "name": "x", "extra": True}], per_page=5)
    res = engine.save_api(cfg_ready, "things", site.url("/items2"), replace=True)
    api = apis.load("things")
    assert api.url.endswith("/items2") and "extra" in [f["name"] for f in api.fields] and res.report_path.is_file()
    assert table(cfg_ready, "SELECT count(*) FROM things") == [(1,)]


def test_replace_with_a_failing_probe_keeps_the_old_settings(cfg_ready, site):
    saved(cfg_ready, site, [item(1)], per_page=5)
    site.route = lambda req: Resp({}, status=404)
    with pytest.raises(engine.NotSaved):
        engine.save_api(cfg_ready, "things", site.url("/gone"), replace=True)
    assert apis.load("things").url.endswith("/items")


# ---------- 429 ----------


@pytest.fixture
def waits(monkeypatch):
    seen = []
    monkeypatch.setattr(engine, "wait_with_countdown", lambda secs, name: seen.append(secs))
    return seen


def limited(site, retry_after, then_ok_after=1):
    """Answer 429 (with Retry-After) the first `then_ok_after` times, then one page of data."""
    def route(req):
        if len(site.requests) <= then_ok_after:
            return Resp({}, status=429, headers={"Retry-After": retry_after} if retry_after is not None else {})
        return Resp({"data": [item(1)]})
    site.route = route


def api_saved(cfg, site):
    site.route = paged([item(1), item(2)], 5)
    engine.save_api(cfg, "things", site.url("/items"))
    site.requests.clear()


def test_429_short_wait_retries_once_and_works(cfg_ready, site, waits):
    api_saved(cfg_ready, site)
    limited(site, "7")
    assert engine.run_api(cfg_ready, "things", pages=1).fetched == 1
    assert waits == [7] and len(site.requests) == 2


def test_429_twice_stops_after_one_retry(cfg_ready, site, waits):
    api_saved(cfg_ready, site)
    limited(site, "5", then_ok_after=99)
    with pytest.raises(LakepullError, match="things says you have hit its limit"):
        engine.run_api(cfg_ready, "things", pages=1)
    assert waits == [5] and len(site.requests) == 2


def test_429_long_wait_stops_at_once_with_time_and_duration(cfg_ready, site, waits):
    api_saved(cfg_ready, site)
    limited(site, "64399", then_ok_after=99)
    with pytest.raises(LakepullError) as e:
        engine.run_api(cfg_ready, "things", pages=1)
    msg = str(e.value)
    assert msg.startswith("things says you have hit its limit. Try again after ") and msg.endswith("(in about 18 hours).")
    assert waits == [] and len(site.requests) == 1


def test_429_limit_of_30_seconds_is_waited_31_is_not(cfg_ready, site, waits):
    api_saved(cfg_ready, site)
    limited(site, "30")
    engine.run_api(cfg_ready, "things", pages=1)
    assert waits == [30]
    site.requests.clear()
    limited(site, "31", then_ok_after=99)
    with pytest.raises(LakepullError, match="in about 31 seconds"):
        engine.run_api(cfg_ready, "things", pages=1)
    assert len(site.requests) == 1


def test_429_without_retry_after_stops_at_once(cfg_ready, site, waits):
    api_saved(cfg_ready, site)
    limited(site, None, then_ok_after=99)
    with pytest.raises(LakepullError, match="hit its limit"):
        engine.run_api(cfg_ready, "things", pages=1)
    assert waits == [] and len(site.requests) == 1


def test_429_http_date_retry_after(cfg_ready, site, waits):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    api_saved(cfg_ready, site)
    limited(site, format_datetime(datetime.now(timezone.utc) + timedelta(hours=2, minutes=1), usegmt=True), then_ok_after=99)
    with pytest.raises(LakepullError, match=r"in about 2 hours( 1 minute)?\)\.$"):
        engine.run_api(cfg_ready, "things", pages=1)


def test_session_does_not_retry_429_itself():
    from lakepull import http

    r = http.make_session(3).get_adapter("http://x").max_retries
    assert 429 not in r.status_forcelist and not r.is_retry("GET", 429, has_retry_after=True)


def test_countdown_writes_one_line_and_sleeps(monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(engine.time, "sleep", slept.append)
    engine.wait_with_countdown(3, "things")
    assert slept == [1, 1, 1] and "trying again in 1s" in capsys.readouterr().err
