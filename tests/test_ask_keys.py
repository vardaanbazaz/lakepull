"""Phase 4e engine pieces: SELECT-only queries, the ready-made questions, Add a key. Quick tests, local server only."""

import json

import duckdb
import keyring
import pytest

from lakepull import apis, ask, cli, engine, keys
from lakepull.errors import LakepullError
from conftest import Resp

SHOP = [
    {"id": 1, "name": "Apple pie", "kind": "food", "price": 4.0},
    {"id": 2, "name": "apple tart", "kind": "food", "price": 6.0},
    {"id": 3, "name": "Pear_juice 100%", "kind": "drink", "price": 3.0},
    {"id": 4, "name": "Tea", "kind": "drink", "price": 2.0},
    {"id": 5, "name": "Mug", "kind": "tool", "price": 9.5},
]


def shop(site, capsys, name="shop"):
    site.route = lambda req: Resp({"data": SHOP})
    assert cli.main(["save", name, site.url("/items")]) == 0
    assert cli.main(["run", name, "--pages", "1"]) == 0
    capsys.readouterr()


def q(cfg, sql):
    res = engine.run_query(cfg, sql, select_only=True)
    return res.columns, res.rows


# ---------- SELECT only ----------


def test_select_only_runs_selects(cfg_ready, site, capsys):
    shop(site, capsys)
    assert q(cfg_ready, "SELECT count(*) AS n FROM shop") == (["n"], [(5,)])
    assert q(cfg_ready, "WITH x AS (SELECT 1 AS a) SELECT a FROM x")[1] == [(1,)]
    assert q(cfg_ready, "FROM shop LIMIT 1")[1][0][0] == 1


@pytest.mark.parametrize(
    "sql",
    ["DELETE FROM shop", "DROP TABLE shop", "INSERT INTO shop (id) VALUES (99)", "SELECT 1; DROP TABLE shop", "COPY shop TO '{out}'", "PRAGMA version", "ATTACH '{out}.db'", "CREATE TABLE x (a INT)"],
)
def test_select_only_refuses_everything_else(cfg_ready, site, capsys, tmp_path, sql):
    shop(site, capsys)
    out = tmp_path / "out.csv"
    with pytest.raises(LakepullError, match="only questions that start with SELECT"):
        engine.run_query(cfg_ready, sql.format(out=out), select_only=True)
    assert not out.exists() and not (tmp_path / "out.csv.db").exists()
    assert q(cfg_ready, "SELECT count(*) FROM shop")[1] == [(5,)]


def test_select_only_cannot_read_files_and_typos_get_duckdbs_words(cfg_ready, site, capsys, tmp_path):
    shop(site, capsys)
    secret = tmp_path / "s.csv"
    secret.write_text("a\n1\n", encoding="utf-8")
    with pytest.raises(LakepullError, match="query failed"):
        engine.run_query(cfg_ready, f"SELECT * FROM read_csv('{secret}')", select_only=True)
    with pytest.raises(LakepullError, match="query failed: .*syntax error"):
        engine.run_query(cfg_ready, "SELEC 1", select_only=True)
    with pytest.raises(LakepullError, match="query failed"):
        engine.run_query(cfg_ready, "SELECT * FROM nope", select_only=True)


def test_the_cli_query_is_unchanged(cfg_ready, site, capsys):
    shop(site, capsys)
    assert engine.run_query(cfg_ready, "SELECT count(*) FROM shop").rows == [(5,)]  # select_only is off unless asked for


# ---------- ready-made questions ----------


def test_table_columns_by_kind(cfg_ready, site, capsys):
    shop(site, capsys)
    c = engine.table_columns(cfg_ready, "shop")
    assert c.text == ["name", "kind"] and c.number == ["id", "price"]
    assert "record_hash" not in c.every and "ingested_at" in c.every


def test_each_preset_gives_the_right_answer(cfg_ready, site, capsys):
    shop(site, capsys)
    c = engine.table_columns(cfg_ready, "shop")
    sql, said = ask.how_many("shop")
    assert q(cfg_ready, sql) == (["rows"], [(5,)]) and said == "how many rows are in shop."
    cols, rows = q(cfg_ready, ask.newest("shop", c.every)[0])
    assert len(rows) == 5 and "record_hash" not in cols
    cols, rows = q(cfg_ready, ask.count_by("shop", "kind")[0])
    assert cols == ["kind", "rows"] and rows[0] == ("food", 2) and sorted(rows) == [("drink", 2), ("food", 2), ("tool", 1)]
    cols, rows = q(cfg_ready, ask.average_by("shop", "price", "kind")[0])
    assert cols == ["kind", "average", "lowest", "highest"]
    assert rows == [("drink", 2.5, 2.0, 3.0), ("food", 5.0, 4.0, 6.0), ("tool", 9.5, 9.5, 9.5)]
    assert [r[1] for r in q(cfg_ready, ask.find("shop", "name", "APPLE", c.every)[0])[1]] == ["Apple pie", "apple tart"]  # not case sensitive


def test_find_takes_the_text_literally(cfg_ready, site, capsys):
    shop(site, capsys)
    names = lambda text: sorted(r[1] for r in q(cfg_ready, ask.find("shop", "name", text, ["id", "name"])[0])[1])  # noqa: E731
    assert names("_juice") == ["Pear_juice 100%"]
    assert names("100%") == ["Pear_juice 100%"]
    assert names("r_j") == ["Pear_juice 100%"] and names("r.j") == [] and names("%") == ["Pear_juice 100%"]  # % and _ are plain characters
    assert names("x' OR '1'='1") == [] and names("'; DROP TABLE shop; --") == []
    assert q(cfg_ready, "SELECT count(*) FROM shop")[1] == [(5,)]


# ---------- Add a key ----------


SECRET = "KEY-SECRET-12345"


def locked(site, capsys, name="locked", good=SECRET):
    """A saved API whose server now wants the key in the X-API-Key header."""
    site.route = lambda req: Resp({"data": SHOP})
    assert cli.main(["save", name, site.url("/items")]) == 0
    capsys.readouterr()
    api = apis.load(name)
    api.auth["needed"] = "yes"
    apis.write(api)
    site.route = lambda req: Resp({"data": SHOP}) if req.headers.get("X-API-Key") == good else Resp({"error": "unauthorized"}, status=401)


def everything_on_disk(cfg):
    return "\n".join(p.read_text(errors="replace") for root in (cfg.data_dir, apis.api_file("x").parent) for p in root.rglob("*") if p.is_file() and p.suffix in (".md", ".json", ".toml"))


def test_add_key_finds_the_place_keeps_the_key_and_probes_again(cfg_ready, site, capsys, fake_keyring):
    locked(site, capsys)
    assert engine.probe_view(cfg_ready, "", "locked").result.outcome == "auth"
    done = engine.add_key(cfg_ready, f"  {SECRET}\n", "locked")
    assert done.view.result.ok and done.stored.where == "keychain" and done.host == "127.0.0.1"
    assert fake_keyring.store == {("lakepull", "127.0.0.1"): SECRET}  # one entry for the host, like `lakepull key set`
    assert apis.load("locked").key_placement.text == "header:X-API-Key"
    assert engine.key_state("locked") == "key stored" and engine.probe_view(cfg_ready, "", "locked").result.ok
    assert SECRET not in everything_on_disk(cfg_ready)


def test_add_key_with_a_wrong_key_stores_nothing(cfg_ready, site, capsys, fake_keyring):
    locked(site, capsys)
    with pytest.raises(LakepullError, match="refused the key in all"):
        engine.add_key(cfg_ready, "wrong-key", "locked")
    assert fake_keyring.store == {} and apis.load("locked").key_placement is None
    engine.add_key(cfg_ready, SECRET, "locked")  # now the place is known
    site.route = lambda req: Resp({"error": "unauthorized"}, status=401)  # the key stops working
    with pytest.raises(LakepullError, match="did not accept that key"):
        engine.add_key(cfg_ready, "another-key", "locked")
    assert fake_keyring.store == {("lakepull", "127.0.0.1"): SECRET}  # the old key is untouched


def test_add_key_for_an_address_that_is_not_saved(cfg_ready, site, fake_keyring):
    site.route = lambda req: Resp({"data": SHOP}) if req.query.get("api_key") == SECRET else Resp({"error": "unauthorized"}, status=401)
    done = engine.add_key(cfg_ready, SECRET, None, site.url("/items"))
    assert done.view.result.ok and done.place == keys.Placement("query", "api_key")
    assert fake_keyring.store == {("lakepull", "127.0.0.1"): SECRET}
    assert SECRET not in everything_on_disk(cfg_ready) and SECRET not in done.view.markdown


def test_add_key_without_a_keychain_says_which_variable(cfg_ready, site, capsys, fake_keyring, monkeypatch):
    locked(site, capsys)
    monkeypatch.setattr(keys, "backend", lambda: keys.Backend(False, "none", "this machine has no keychain service"))
    done = engine.add_key(cfg_ready, SECRET, "locked")
    assert done.view.result.ok and done.stored.where == "env" and done.stored.env == "LAKEPULL_KEY_127_0_0_1"
    assert fake_keyring.store == {} and SECRET not in everything_on_disk(cfg_ready)


def test_add_key_empty_or_broken_value(cfg_ready, site, capsys):
    locked(site, capsys)
    for bad in ("", "   ", "a\nb"):
        with pytest.raises(LakepullError):
            engine.add_key(cfg_ready, bad, "locked")
