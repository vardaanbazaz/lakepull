import duckdb
import pytest

from lakepull import schema
from lakepull.errors import LakepullError
from lakepull.load import inspect, upsert
from lakepull.transform import transform


def load(cfg, records, key="id", name="things"):
    existing = inspect(cfg.db_path, name)
    t = transform(records, key, existing.columns if existing else {})
    return upsert(cfg.db_path, cfg.lake_dir, name, name, t.columns, t.rows)


def rows(cfg, sql="SELECT id, name FROM things ORDER BY id"):
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_upsert_idempotent(cfg_ready):
    batch = [{"id": "a1", "name": "a"}, {"id": "a2", "name": "b"}]
    first, second = load(cfg_ready, batch), load(cfg_ready, batch)
    assert (first.new, first.updated) == (2, 0)
    assert (second.new, second.updated) == (0, 2)
    assert len(rows(cfg_ready)) == 2


def test_upsert_updates_changed_values_and_adds_new_columns_keeping_old_values(cfg_ready):
    load(cfg_ready, [{"id": "a1", "name": "a", "old": "keep"}])
    load(cfg_ready, [{"id": "a1", "name": "b", "extra": 5}])  # `old` not sent this time
    assert rows(cfg_ready, "SELECT id, name, old, extra FROM things") == [("a1", "b", "keep", 5)]


def test_inspect_reports_columns_and_key(cfg_ready):
    assert inspect(cfg_ready.db_path, "things") is None
    load(cfg_ready, [{"id": "a1", "n": 1}])
    info = inspect(cfg_ready.db_path, "things")
    assert info.key == "id" and info.columns == {"id": "VARCHAR", "n": "BIGINT", "ingested_at": "TIMESTAMP WITH TIME ZONE"}


def test_parquet_contains_rows_and_is_partitioned(cfg_ready):
    out = load(cfg_ready, [{"id": "a1"}, {"id": "a2"}])
    n = duckdb.connect().execute("SELECT count(*) FROM read_parquet(?)", [str(out.parquet)]).fetchone()[0]
    assert n == 2
    assert out.parquet.is_relative_to(cfg_ready.lake_dir / "things")
    assert all(p in str(out.parquet) for p in ("year=", "month=", "day="))


def test_parquet_names_unique_even_in_same_second(cfg_ready):
    paths = {load(cfg_ready, [{"id": "a1"}]).parquet for _ in range(5)}
    assert len(paths) == 5 and all(p.exists() for p in paths)


def test_failed_load_rolls_back(cfg_ready, monkeypatch):
    load(cfg_ready, [{"id": "a1", "name": "a"}])
    import lakepull.load as mod

    monkeypatch.setattr(mod, "parquet_path", lambda *a: cfg_ready.lake_dir / "no" / "\0bad.parquet")
    with pytest.raises(Exception):
        load(cfg_ready, [{"id": "a2", "name": "b"}])
    assert [r[0] for r in rows(cfg_ready)] == ["a1"]


def test_identifier_validation_and_quoting():
    assert schema.ident("cats") == '"cats"'
    for bad in ["x; DROP TABLE y", 'a"b', "1abc", "", "a b"]:
        with pytest.raises(LakepullError):
            schema.ident(bad)
