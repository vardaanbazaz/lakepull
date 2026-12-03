import logging

from lakepull.sources.breweries import COLUMNS
from lakepull.transform import transform

NAMES = [c.name for c in COLUMNS]


def row_dict(row):
    return dict(zip(NAMES, row))


def test_coerces_by_sql_type_and_strips():
    res = transform([{"id": "a", "name": "  X ", "longitude": "2.5", "latitude": "bad", "phone": ""}], COLUMNS)
    r = row_dict(res.rows[0])
    assert r["name"] == "X"
    assert r["longitude"] == 2.5
    assert r["latitude"] is None
    assert r["phone"] is None


def test_drops_rows_without_id_and_counts(caplog):
    caplog.set_level(logging.WARNING)
    res = transform([{"id": None}, {"name": "no id"}, {"id": "  "}, {"id": "ok"}], COLUMNS)
    assert [row_dict(r)["id"] for r in res.rows] == ["ok"]
    assert res.dropped_no_id == 3
    assert "dropped 3" in caplog.text


def test_dedups_within_batch_last_wins():
    res = transform([{"id": "a", "name": "old"}, {"id": "a", "name": "new"}], COLUMNS)
    assert len(res.rows) == 1
    assert row_dict(res.rows[0])["name"] == "new"
    assert res.duplicates == 1


def test_logs_ignored_fields(caplog):
    caplog.set_level(logging.WARNING)
    res = transform([{"id": "a", "brand_new": 1}, {"id": "b", "other": 2}], COLUMNS)
    assert res.ignored_fields == ["brand_new", "other"]
    assert "brand_new, other" in caplog.text


def test_nested_values_become_null():
    res = transform([{"id": "a", "name": {"x": 1}}], COLUMNS)
    assert row_dict(res.rows[0])["name"] is None
