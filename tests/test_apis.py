import pytest

from lakepull import apis, engine
from lakepull.errors import LakepullError
from conftest import item, paged


@pytest.mark.parametrize("name", ["cats", "open_meteo", "a1", "x" * 40])
def test_good_names(name):
    assert apis.check_name(name) == name


@pytest.mark.parametrize("name", ["Cats", "a-b", "1cats", "", "a b", "../x", "a/b", "x" * 41, "_x", "café"])
def test_bad_names_rejected_before_anything_is_written(name, cfg_ready, site):
    with pytest.raises(LakepullError, match="not a valid API name"):
        engine.save_api(cfg_ready, name, site.url())
    assert not site.requests and apis.names() == []


def test_toml_round_trip_with_awkward_text(cfg_ready):
    api = apis.SavedApi(
        "t", 'https://x.test/a?q="1"&r=\\', "2026-01-01T00:00:00+00:00", ["a", "b"],
        {"X-Note": 'say "hi" é \U0001F600'},
        {"style": "offset", "confidence": "confirmed", "via": "body", "param": "offset", "next_key": ["next"], "next_is_url": True},
        [{"name": "id", "type": "BIGINT"}], "id", {"needed": "no", "header_names": ["X-Api-Key"], "query_params": []},
    )
    apis.write(api)
    back = apis.load("t")
    assert back.auth.pop("status")  # placeholder added on write
    assert back == api


def test_damaged_file_names_the_api_and_the_fix(cfg_ready):
    apis.apis_dir().mkdir(parents=True)
    apis.api_file("bad").write_text("name = ")
    with pytest.raises(LakepullError, match=r"'bad'.*damaged.*lakepull save bad"):
        apis.load("bad")


def test_secrets_never_reach_the_settings_file(cfg_ready, site):
    site.route = paged([item(1), item(2)], per_page=5)
    res = engine.save_api(
        cfg_ready, "keyed", site.url("/items") + "?api_key=abcd1234&lang=en",
        [("X-API-Key", "s3cr3t-value"), ("Authorization", "Bearer abc"), ("X-Plain", "ok")],
    )
    text = apis.api_file("keyed").read_text()
    assert "s3cr3t-value" not in text and "abcd1234" not in text and "Bearer" not in text
    assert 'header_names = ["X-API-Key", "Authorization"]' in text and 'query_params = ["api_key"]' in text
    assert res.api.url.endswith("?lang=en") and res.api.headers == {"X-Plain": "ok"}
    assert "abcd1234" not in res.report_path.read_text() and "s3cr3t-value" not in res.report_path.read_text()
