"""Identifier columns stay text, `save --dates`, `show` types from the table."""

from datetime import datetime

import pytest

from lakepull import apis, cli, engine, load
from lakepull.schema import ID_WORDS, infer_type, looks_like_id
from lakepull.transform import transform
from conftest import paged


@pytest.mark.parametrize("name", ["id", "ID", "Id", "user_id", "station_id", "stationId", "stationID", "station-id", "station id", "pollutant_id", "uid", "Pincode", "pin_code", "pinCode", "pin", "zip_code", "phone", "Mobile_no", "mobile", "contact", "account_no", "aadhaar", "ifsc", "state_code", "id2", "userid", "mobileno", "phoneno", "contactno", "accountno", "regno", "rollno", "pinno", "aadhaarno", "empid", "custid", "UserID"])
def test_identifier_names(name):
    assert looks_like_id(name) and infer_type(["560001", "560002"], name=name) == "VARCHAR"


@pytest.mark.parametrize("name", ["avg_value", "latitude", "count", "price", "", "paid", "valid", "shipping", "mapping", "barcode_scan", "barcode", "decoder", "Pinterest"])
def test_other_names_still_become_numbers(name):
    assert not looks_like_id(name) and infer_type(["560001", "560002"], name=name) == "BIGINT"


def test_json_numbers_in_an_id_column_stay_numbers_and_the_list_is_one_place():
    assert infer_type([1, 2], name="id") == "BIGINT"
    assert "pincode" in ID_WORDS


def test_id_column_loads_as_text_end_to_end(cfg_ready, site):
    site.route = paged([{"id": "1", "pincode": "560001", "n": "5"}, {"id": "2", "pincode": "560002", "n": "6"}], per_page=5)
    engine.save_api(cfg_ready, "p", site.url())
    engine.run_api(cfg_ready, "p")
    cols = load.inspect(cfg_ready.db_path, "p").columns
    assert (cols["id"], cols["pincode"], cols["n"]) == ("VARCHAR", "VARCHAR", "BIGINT")


# ---------- --dates ----------

AMB = [{"id": "a", "d": "04-12-2026 14:00:00"}, {"id": "b", "d": "05-11-2026 09:00:00"}]


def test_dates_day_first_converts_ambiguous_values():
    t = transform(AMB, "id", {}, "day-first")
    assert {c.name: c.sql_type for c in t.columns}["d"] == "TIMESTAMP" and t.notes == []
    assert t.rows[0][1] == datetime(2026, 12, 4, 14)


def test_dates_month_first_reads_the_other_way():
    t = transform(AMB, "id", {}, "month-first")
    assert t.rows[0][1] == datetime(2026, 4, 12, 14) and t.rows[1][1] == datetime(2026, 5, 11, 9)


def test_dates_set_but_a_value_does_not_fit_stays_text_with_a_note():
    t = transform([{"id": "a", "d": "13-01-2026"}], "id", {}, "month-first")
    assert {c.name: c.sql_type for c in t.columns}["d"] == "VARCHAR" and "not valid month-first dates" in t.notes[0]


def test_without_dates_behaviour_is_unchanged():
    t = transform(AMB, "id", {})
    assert {c.name: c.sql_type for c in t.columns}["d"] == "VARCHAR" and "Column d" in t.notes[0]


def test_save_dates_is_stored_used_by_run_and_explained_by_show(cfg_ready, site, capsys):
    site.route = paged(AMB, per_page=5)
    assert cli.main(["save", "d", site.url(), "--dates", "day-first"]) == 0
    assert apis.load("d").dates == "day-first"
    assert cli.main(["run", "d"]) == 0
    assert load.inspect(cfg_ready.db_path, "d").columns["d"] == "TIMESTAMP"
    capsys.readouterr()
    cli.main(["show", "d"])
    out = capsys.readouterr().out
    assert "dates:        day-first (day first: 04-12-2026 is 4 December 2026)" in out
    assert "  d  TIMESTAMP" in out and "real column types of the table" in out


def test_bad_dates_value_is_refused(cfg_ready, site):
    with pytest.raises(SystemExit) as e:
        cli.main(["save", "d", site.url(), "--dates", "sideways"])
    assert e.value.code == 2


def test_show_without_dates_or_table_says_so_and_shows_saved_types(cfg_ready, site, capsys):
    site.route = paged(AMB, per_page=5)
    cli.main(["save", "d", site.url()])
    capsys.readouterr()
    cli.main(["show", "d"])
    out = capsys.readouterr().out
    assert "dates:        order not set" in out and "does not exist yet" in out and "  d  VARCHAR" in out


def test_replace_dates_on_an_existing_table_keeps_it(cfg_ready, site):
    site.route = paged(AMB, per_page=5)
    engine.save_api(cfg_ready, "d", site.url())
    engine.run_api(cfg_ready, "d")
    assert load.inspect(cfg_ready.db_path, "d").columns["d"] == "VARCHAR"
    engine.save_api(cfg_ready, "d", site.url(), replace=True, dates="day-first")
    assert apis.load("d").dates == "day-first"
    r = engine.run_api(cfg_ready, "d")  # the table keeps its text type: its types win
    assert load.inspect(cfg_ready.db_path, "d").columns["d"] == "VARCHAR" and r.updated == 2


# ---------- save --replace on an existing table ----------


def test_replace_dates_on_an_existing_table_says_so_and_gives_the_commands(cfg_ready, site, capsys):
    site.route = paged(AMB, per_page=5)
    cli.main(["save", "d", site.url(), "--match", "id"])
    cli.main(["run", "d"])
    capsys.readouterr()
    assert cli.main(["save", "d", site.url(), "--replace", "--match", "id", "--dates", "day-first"]) == 0
    out = capsys.readouterr().out
    assert "Note: --dates day-first is saved, but the table 'd' already exists and its columns keep the types they have" in out
    assert "    lakepull remove d\n" in out and f"    lakepull save d {site.url()} --match id --dates day-first\n" in out and "    lakepull run d" in out
    assert out.index("Note:") < out.index("Next: lakepull run d")


def test_no_note_when_dates_did_not_change_or_there_is_no_table(cfg_ready, site, capsys):
    site.route = paged(AMB, per_page=5)
    cli.main(["save", "d", site.url(), "--dates", "day-first"])
    assert "Note:" not in capsys.readouterr().out  # first save
    assert "Note:" not in (cli.main(["save", "d", site.url(), "--replace", "--dates", "month-first"]), capsys.readouterr().out)[1]  # no table yet
    cli.main(["run", "d"])
    capsys.readouterr()
    cli.main(["save", "d", site.url(), "--replace", "--dates", "month-first"])
    assert "Note:" not in capsys.readouterr().out  # same setting as before
    cli.main(["save", "d", site.url(), "--replace"])
    assert "--dates (not set) is saved" in capsys.readouterr().out


def test_rebuild_command_keeps_key_in_headers_and_quotes():
    api = apis.SavedApi("a", "https://x.test/r?format=json&limit=10", "", headers={"X-Team": "red blue"}, auth={"key_in": "query:api-key"}, match=["s", "p"], dates="day-first")
    assert engine._rebuild_command(api) == "lakepull save a 'https://x.test/r?format=json&limit=10' --header 'X-Team: red blue' --key-in query:api-key --match s,p --dates day-first"


def test_run_together_names_are_listed_in_the_same_module():
    assert {"userid", "mobileno", "phoneno", "contactno", "accountno", "regno", "rollno", "pinno", "aadhaarno", "empid", "custid"} <= ID_WORDS
    assert not looks_like_id("userids") and not looks_like_id("mobilenos")  # exact names only


# ---------- widening: decimals make DOUBLE, only non-numbers make text ----------


def _table_cols(cfg, name="w"):
    return load.inspect(cfg.db_path, name).columns


def _types_and_values(cfg, sql):
    import duckdb

    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_decimal_in_a_whole_number_column_of_an_existing_table_makes_double(cfg_ready, site, capsys):
    site.route = paged([{"id": "a", "n": 1}, {"id": "b", "n": 2}], per_page=5)
    cli.main(["save", "w", site.url()])
    cli.main(["run", "w"])
    assert _table_cols(cfg_ready)["n"] == "BIGINT"
    site.route = paged([{"id": "c", "n": 2.5}, {"id": "d", "n": "3.25"}, {"id": "e", "n": 4}], per_page=5)
    capsys.readouterr()
    assert cli.main(["run", "w"]) == 0
    out = capsys.readouterr().out
    assert "column n changed from whole numbers to decimal numbers (DOUBLE) because of value 2.5; existing values kept" in out and "to text" not in out
    assert _table_cols(cfg_ready)["n"] == "DOUBLE"
    assert _types_and_values(cfg_ready, "SELECT n FROM w ORDER BY id") == [(1.0,), (2.0,), (2.5,), (3.25,), (4.0,)]
    assert {f["name"]: f["type"] for f in apis.load("w").fields}["n"] == "DOUBLE"


def test_a_non_number_in_a_whole_number_column_still_makes_text(cfg_ready, site, capsys):
    site.route = paged([{"id": "a", "n": 1}], per_page=5)
    cli.main(["save", "w", site.url()])
    cli.main(["run", "w"])
    site.route = paged([{"id": "b", "n": 2.5}, {"id": "c", "n": "many"}], per_page=5)
    capsys.readouterr()
    cli.main(["run", "w"])
    out = capsys.readouterr().out
    assert "changed to text because of value 'many'" in out and "DOUBLE" not in out
    assert _table_cols(cfg_ready)["n"] == "VARCHAR"
    assert _types_and_values(cfg_ready, "SELECT n FROM w ORDER BY id") == [("1",), ("2.5",), ("many",)]


def test_a_decimal_in_a_key_column_is_still_refused():
    from lakepull.errors import LakepullError

    with pytest.raises(LakepullError, match="key column"):
        transform([{"id": 1.5}], "id", {"id": "BIGINT"})


# ---------- offset paging overlap note ----------


def overlapping(items, per_page, shift):
    """Offset paging whose window slides back by `shift` records on every later page: the data 'changed while paging'."""
    from conftest import Resp

    def route(req):
        off = int(req.query.get("offset", 0))
        start = max(0, off - shift * (off // per_page))
        return Resp({"data": items[start : start + per_page]})

    return route


def test_overlap_over_ten_percent_gets_a_note(cfg_ready, site):
    items = [{"id": f"r{i}", "v": i} for i in range(40)]
    site.route = overlapping(items, 10, 0)
    engine.save_api(cfg_ready, "o", site.url("/items?limit=10"))
    assert apis.load("o").pagination["style"] == "offset"
    site.route = overlapping(items, 10, 3)  # every later page repeats 3 records
    r = engine.run_api(cfg_ready, "o", pages=4)
    assert r.duplicates == 9 and r.fetched == 40
    note = next(n for n in r.notes if "repeated one from an earlier page" in n)
    assert "9 records of 40 fetched (22%)" in note and "may also have been missed" in note and "limit=500" in note


def test_small_overlap_or_other_paging_gets_no_note(cfg_ready, site):
    items = [{"id": f"r{i}", "v": i} for i in range(40)]
    site.route = overlapping(items, 10, 0)
    engine.save_api(cfg_ready, "o", site.url("/items?limit=10"))
    site.route = overlapping(items, 10, 1)  # 3 repeats of 40: 7.5%
    assert not any("earlier page" in n for n in engine.run_api(cfg_ready, "o", pages=4).notes)
    site.route = paged([{"id": 1}, {"id": 1}, {"id": 1}, {"id": 2}], per_page=2)
    engine.save_api(cfg_ready, "p", site.url())
    assert not any("earlier page" in n for n in engine.run_api(cfg_ready, "p", pages=2).notes)  # page-number paging
