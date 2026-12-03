import duckdb

from lakepull import cli


def test_sources(capsys):
    assert cli.main(["sources"]) == 0
    assert capsys.readouterr().out.split() == ["breweries"]


def test_init(capsys):
    assert cli.main(["init"]) == 0
    out = capsys.readouterr().out
    assert "created config" in out and "data folder" in out
    assert cli.main(["init"]) == 0
    assert "kept existing" in capsys.readouterr().out


def test_run_without_init_sets_up_config_and_data_folder(api, make_brewery, capsys):
    from lakepull import config

    api.script = [(200, [make_brewery(1)]), (200, [])]
    assert not config.config_file().exists()
    assert cli.main(["run", "breweries", "--pages", "2"]) == 0
    assert config.config_file().is_file()
    assert config.load_config().db_path.is_file()
    assert "1 new" in capsys.readouterr().out


def test_query_without_init_sets_up_then_says_no_database(capsys):
    from lakepull import config

    assert cli.main(["query", "SELECT 1"]) == 1
    assert "no database yet" in capsys.readouterr().err
    assert config.config_file().is_file()


def test_run_unknown_source(cfg_ready, capsys):
    assert cli.main(["run", "nope"]) == 1
    assert "unknown source" in capsys.readouterr().err


def test_bad_pages_rejected(cfg_ready, capsys):
    try:
        cli.main(["run", "breweries", "--pages", "0"])
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("expected argparse exit")


def test_run_then_query(cfg_ready, api, make_brewery, capsys):
    api.script = [(200, [make_brewery(1), make_brewery(1), make_brewery(2, extra_field="x")]), (200, [])]
    assert cli.main(["run", "breweries", "--pages", "3"]) == 0
    assert "2 new, 0 updated" in capsys.readouterr().out
    api.requests.clear()  # script position follows the request count
    assert cli.main(["run", "breweries", "--pages", "3"]) == 0
    assert "0 new, 2 updated" in capsys.readouterr().out

    assert cli.main(["query", "SELECT count(*) AS n FROM breweries"]) == 0
    out = capsys.readouterr().out
    assert "n" in out and "2" in out


def test_default_pages_used(cfg_ready, api, make_brewery):
    api.script = [(200, [make_brewery(1)])]  # never empty: page count decides
    assert cli.main(["run", "breweries"]) == 0
    assert len(api.requests) == cfg_ready.default_pages


def test_run_403_exit_code(cfg_ready, api, capsys):
    api.script = [(403, {})]
    assert cli.main(["run", "breweries", "--pages", "1"]) == 1
    assert "403 Forbidden" in capsys.readouterr().err


def test_query_no_db(cfg_ready, capsys):
    assert cli.main(["query", "SELECT 1"]) == 1
    assert "no database yet" in capsys.readouterr().err


def test_query_bad_sql_and_read_only(cfg_ready, api, make_brewery, capsys):
    api.script = [(200, [make_brewery(1)]), (200, [])]
    cli.main(["run", "breweries", "--pages", "1"])
    capsys.readouterr()
    assert cli.main(["query", "SELEKT nope"]) == 1
    assert "query failed" in capsys.readouterr().err
    assert cli.main(["query", "DROP TABLE breweries"]) == 1
    assert "query failed" in capsys.readouterr().err
    con = duckdb.connect(str(cfg_ready.db_path), read_only=True)
    assert con.execute("SELECT count(*) FROM breweries").fetchone()[0] == 1
