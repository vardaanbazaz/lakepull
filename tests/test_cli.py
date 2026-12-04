import pytest

from lakepull import apis, cli, config
from conftest import Resp, item, paged


def out_err(capsys):
    c = capsys.readouterr()
    return c.out, c.err


def test_init(capsys):
    assert cli.main(["init"]) == 0
    assert "created config" in capsys.readouterr().out
    assert cli.main(["init"]) == 0
    assert "kept existing" in capsys.readouterr().out


def test_sources_command_is_gone():
    with pytest.raises(SystemExit) as e:
        cli.main(["sources"])
    assert e.value.code == 2


def test_whole_flow(cfg_ready, site, capsys, monkeypatch, tmp_path):
    site.route = paged([item(i) for i in range(1, 6)], per_page=2)
    url = site.url("/items")

    assert cli.main(["list"]) == 0
    out, _ = out_err(capsys)
    assert "No APIs saved yet" in out and "breweries" in out  # built-in example is offered, not yet saved

    assert cli.main(["save", "things", url]) == 0
    out, _ = out_err(capsys)
    assert out.startswith("Verdict: Works") and "Saved API 'things'" in out and "primary key:  id" in out
    assert "records at:   data" in out and "page numbers (?page), confirmed" in out

    assert cli.main(["list"]) == 0
    out, _ = out_err(capsys)
    assert "things" in out and "never run" in out

    assert cli.main(["run", "things", "--pages", "2"]) == 0
    out, err = out_err(capsys)
    assert "fetched 4 records from 2 page(s): 4 new, 0 updated" in out and "matched on: id" in out and err == ""

    assert cli.main(["list"]) == 0
    out, _ = out_err(capsys)
    assert "never run" not in out and " 4" in out

    assert cli.main(["show", "things"]) == 0
    out, _ = out_err(capsys)
    assert "latest report: " in out and ".md" in out and "address_city" in out

    assert cli.main(["data", "things", "--limit", "2"]) == 0
    out, _ = out_err(capsys)
    assert "showing 2 of 4 rows" in out and "Item " in out

    assert cli.main(["query", "SELECT count(*) AS n FROM things"]) == 0
    out, _ = out_err(capsys)
    assert out.startswith("Tables used: things\n") and "4" in out

    dest = tmp_path / "t.csv"
    assert cli.main(["export", "things", "--csv", str(dest)]) == 0
    assert "exported 4 rows as csv" in capsys.readouterr().out and dest.is_file()

    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert cli.main(["remove", "things"]) == 0
    out, _ = out_err(capsys)
    assert "removed settings" in out and "kept its data" in out and not apis.exists("things")
    assert cli.main(["data", "things"]) == 1  # no settings any more: says so
    assert "no saved API named 'things'" in capsys.readouterr().err

    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert cli.main(["remove", "things"]) == 0
    assert "deleted its table" in capsys.readouterr().out
    assert cli.main(["remove", "things"]) == 1


def test_remove_without_an_answer_keeps_data(cfg_ready, site, capsys, monkeypatch):
    site.route = paged([item(1)], per_page=5)
    cli.main(["save", "things", site.url()])
    cli.main(["run", "things", "--pages", "1"])
    capsys.readouterr()

    def no_tty(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_tty)
    assert cli.main(["remove", "things"]) == 0
    assert "kept its data" in capsys.readouterr().out and config.load_config().db_path.is_file()


def test_errors_name_the_api_and_exit_1(cfg_ready, site, capsys):
    assert cli.main(["save", "Bad Name", site.url()]) == 1
    assert "not a valid API name" in capsys.readouterr().err
    assert cli.main(["run", "nope"]) == 1
    assert "no saved API named 'nope'" in capsys.readouterr().err
    site.route = lambda req: Resp({}, status=404)
    assert cli.main(["save", "gone", site.url()]) == 1
    assert "Nothing saved for API 'gone'" in capsys.readouterr().err
    assert cli.main(["query", "SELECT 1"]) == 1
    assert "no database yet" in capsys.readouterr().err


def test_bad_arguments(cfg_ready):
    for argv in (["run", "x", "--pages", "0"], ["export", "x"], ["export", "x", "--csv", "--json"], ["save", "x", "u", "--pages", "9"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 2


def test_secret_header_never_printed_or_saved(cfg_ready, site, capsys):
    site.route = paged([item(1)], per_page=5)
    assert cli.main(["save", "k", site.url(), "--header", "X-API-Key: hunter2hunter2"]) == 0
    out, err = out_err(capsys)
    assert "hunter2" not in out + err and "X-API-Key" in out and "not saved" in out
    assert cli.main(["run", "k"]) == 1
    assert "lakepull key set k" in capsys.readouterr().err


def test_show_explains_matching_in_plain_words(cfg_ready, site, capsys):
    site.route = paged([{"fact": "a"}, {"fact": "b"}], per_page=5)
    cli.main(["save", "facts", site.url()])
    capsys.readouterr()
    cli.main(["show", "facts"])
    assert "matched by their full content, so a changed record becomes a new row" in capsys.readouterr().out
    site.route = paged([item(1)], per_page=5)
    cli.main(["save", "ids", site.url()])
    capsys.readouterr()
    cli.main(["show", "ids"])
    assert "a record with the same id updates its row" in capsys.readouterr().out


def test_run_all_warns_and_replace_and_widening_messages(cfg_ready, site, capsys):
    site.route = paged([item(i, n=1) for i in range(1, 6)], per_page=2)
    cli.main(["save", "things", site.url()])
    assert cli.main(["save", "things", site.url()]) == 1
    assert "--replace" in capsys.readouterr().err
    assert cli.main(["save", "things", site.url(), "--replace"]) == 0
    assert "Replaced settings of API 'things'" in capsys.readouterr().out
    assert cli.main(["run", "things", "--all"]) == 0
    out, err = out_err(capsys)
    assert "fetched 5 records" in out and "--all fetches every page" in err
    site.route = paged([item(6, n="x")], per_page=5)
    assert cli.main(["run", "things", "--pages", "1"]) == 0
    assert "column n changed to text because of value 'x'" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["run", "things", "--all", "--pages", "2"])
