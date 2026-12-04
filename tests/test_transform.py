import pytest

from lakepull import schema
from lakepull.errors import LakepullError
from lakepull.transform import flatten, record_hash, transform


def names(t):
    return [c.name for c in t.columns]


def test_flatten_one_level_deeper_and_lists_become_json_values():
    flat = flatten({"id": 1, "address": {"city": "X", "geo": {"lat": 1}}, "tags": ["a"], "empty": {}})
    assert flat == {"id": 1, "address_city": "X", "address_geo": {"lat": 1}, "tags": ["a"], "empty": {}}


def test_column_names_cleaned_and_made_unique_and_reserved_names_avoided():
    flat = flatten({"Brand Name": 1, "brand-name": 2, "2fa": 3, "ingested_at": 4, "record_hash": 5})
    assert list(flat) == ["brand_name", "brand_name_2", "f_2fa", "ingested_at_2", "record_hash_2"]


def test_json_text_for_nested_values():
    t = transform([{"id": 1, "tags": ["a", "b"], "geo": {"x": {"y": 1}}}], "id", {})
    row = dict(zip(names(t), t.rows[0]))
    assert row["tags"] == '["a","b"]'
    assert row["geo_x"] == '{"y":1}'


def test_types_inferred_from_values_and_existing_table_types_win():
    t = transform([{"id": 1, "n": 2, "f": 1.5, "m": 2, "ok": True, "s": "x"}, {"id": 2, "n": 3, "f": 2, "m": 2.5, "ok": False, "s": "y"}], "id", {})
    assert {c.name: c.sql_type for c in t.columns} == {"id": "BIGINT", "n": "BIGINT", "f": "DOUBLE", "m": "DOUBLE", "ok": "BOOLEAN", "s": "VARCHAR"}
    t = transform([{"id": "a", "n": "7"}], "id", {"id": "VARCHAR", "n": "DOUBLE"})
    assert t.rows == [("a", 7.0)]


def test_value_that_does_not_fit_turns_the_column_to_text_and_keeps_every_value():
    t = transform([{"id": 1, "n": 1}, {"id": 2, "n": "oops"}, {"id": 3, "n": 2.5}], "id", {"id": "BIGINT", "n": "BIGINT"})
    assert [r[1] for r in t.rows] == ["1", "oops", "2.5"]
    assert t.widened == {"n": ("BIGINT", "'oops'")}
    assert [c.sql_type for c in t.columns] == ["BIGINT", "VARCHAR"]


def test_key_column_that_cannot_hold_a_value_is_an_error_not_a_loss():
    with pytest.raises(LakepullError, match="key column 'id' is BIGINT"):
        transform([{"id": 1}, {"id": "x"}], "id", {"id": "BIGINT"})


def test_rows_without_key_dropped_and_counted_duplicates_last_wins():
    t = transform([{"id": None}, {"name": "x"}, {"id": "  "}, {"id": "a", "v": 1}, {"id": "a", "v": 2}, "junk"], "id", {})
    assert t.rows == [("a", None, 2)]
    assert (t.dropped_no_key, t.duplicates, t.not_objects) == (3, 1, 1)


def test_hash_key_when_no_primary_key():
    t = transform([{"fact": "a"}, {"fact": "a"}, {"fact": "b"}], None, {})
    assert names(t) == ["record_hash", "fact"]
    assert len(t.rows) == 2 and t.duplicates == 1
    assert t.rows[0][0] == record_hash({"fact": "a"})
    assert record_hash({"a": 1, "b": 2}) == record_hash({"b": 2, "a": 1})


def test_only_columns_in_batch_are_returned():
    t = transform([{"id": 1, "a": "x"}], "id", {"id": "BIGINT", "a": "VARCHAR", "gone": "VARCHAR"})
    assert names(t) == ["id", "a"]


def test_coerce_edge_cases():
    assert schema.coerce(" x ", "VARCHAR") == "x"
    assert schema.coerce("", "VARCHAR") is None
    assert schema.coerce(True, "VARCHAR") == "true"
    assert schema.coerce(9007199254740993, "BIGINT") == 9007199254740993
    assert schema.coerce("5.0", "BIGINT") == 5
    assert schema.coerce("true", "BOOLEAN") is True
