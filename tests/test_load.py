import duckdb
import pytest

from lakepull import schema
from lakepull.errors import LakepullError
from lakepull.load import upsert
from lakepull.sources.breweries import COLUMNS
from lakepull.transform import transform


def load(cfg, records):
    res = transform(records, COLUMNS)
    return upsert(cfg.db_path, cfg.lake_dir, "breweries", "breweries", COLUMNS, res.rows)


def rows(cfg, sql="SELECT id, name FROM breweries ORDER BY id"):
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_upsert_idempotent(cfg_ready, make_brewery):
    batch = [make_brewery(1), make_brewery(2)]
    first = load(cfg_ready, batch)
    second = load(cfg_ready, batch)
    assert (first.new, first.updated) == (2, 0)
    assert (second.new, second.updated) == (0, 2)
    assert len(rows(cfg_ready)) == 2


def test_upsert_updates_changed_values(cfg_ready, make_brewery):
    load(cfg_ready, [make_brewery(1)])
    load(cfg_ready, [{**make_brewery(1), "name": "Renamed"}])
    assert rows(cfg_ready) == [("b1", "Renamed")]


def test_duplicate_ids_in_batch_write_one_row(cfg_ready, make_brewery):
    out = load(cfg_ready, [make_brewery(1), {**make_brewery(1), "name": "Last"}])
    assert (out.new, out.updated) == (1, 0)
    assert rows(cfg_ready) == [("b1", "Last")]


def test_parquet_contains_rows(cfg_ready, make_brewery):
    out = load(cfg_ready, [make_brewery(1), make_brewery(2)])
    con = duckdb.connect()
    n = con.execute("SELECT count(*) FROM read_parquet(?)", [str(out.parquet)]).fetchone()[0]
    assert n == 2
    assert out.parquet.is_relative_to(cfg_ready.lake_dir / "breweries")
    assert "year=" in str(out.parquet) and "month=" in str(out.parquet) and "day=" in str(out.parquet)


def test_parquet_names_unique_even_in_same_second(cfg_ready, make_brewery):
    paths = {load(cfg_ready, [make_brewery(1)]).parquet for _ in range(5)}
    assert len(paths) == 5
    assert all(p.exists() for p in paths)


def test_failed_load_rolls_back(cfg_ready, make_brewery, monkeypatch):
    load(cfg_ready, [make_brewery(1)])
    import lakepull.load as mod

    monkeypatch.setattr(mod, "parquet_path", lambda *a: cfg_ready.lake_dir / "no" / "\0bad.parquet")
    with pytest.raises(Exception):
        load(cfg_ready, [make_brewery(2)])
    assert [r[0] for r in rows(cfg_ready)] == ["b1"]


def test_identifier_validation_and_quoting():
    assert schema.ident("breweries") == '"breweries"'
    for bad in ["x; DROP TABLE y", 'a"b', "1abc", "", "a b"]:
        with pytest.raises(LakepullError):
            schema.ident(bad)


def test_ddl_update_insert_derived_from_one_list():
    assert schema.insert_columns(COLUMNS)[-1] == "ingested_at"
    assert "id" not in schema.update_columns(COLUMNS)
    assert "ingested_at" in schema.update_columns(COLUMNS)
    assert schema.build_ddl("breweries", COLUMNS).count("PRIMARY KEY") == 1
