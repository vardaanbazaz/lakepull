import pytest

from lakepull import http
from lakepull.errors import LakepullError
from lakepull.sources import breweries


def session():
    return http.make_session(max_retries=2, backoff=0)


def test_paginates_and_sends_user_agent(api, make_brewery):
    api.script = [(200, [make_brewery(1), make_brewery(2)]), (200, [make_brewery(3)]), (200, [])]
    out = breweries.fetch(session(), pages=5, timeout=5)
    assert [r["id"] for r in out] == ["b1", "b2", "b3"]
    assert len(api.requests) == 3  # stops at the empty page, not at 5
    assert "page=1" in api.requests[0]["path"] and "per_page=50" in api.requests[0]["path"]
    assert api.requests[0]["ua"] == "lakepull/0.1 (+https://github.com/vardaanbazaz/lakepull)"


def test_pages_limit(api, make_brewery):
    api.script = [(200, [make_brewery(1)])]
    breweries.fetch(session(), pages=2, timeout=5)
    assert len(api.requests) == 2


def test_non_list_is_error_not_end_of_data(api):
    api.script = [(200, {"message": "rate limited"})]
    with pytest.raises(LakepullError, match="expected a JSON list"):
        breweries.fetch(session(), pages=1, timeout=5)


def test_403_clear_message_no_retry(api):
    api.script = [(403, {})]
    with pytest.raises(LakepullError, match="403 Forbidden"):
        breweries.fetch(session(), pages=1, timeout=5)
    assert len(api.requests) == 1


def test_retries_5xx_then_succeeds(api, make_brewery):
    api.script = [(503, {}), (503, {}), (200, [make_brewery(1)])]
    out = breweries.fetch(session(), pages=1, timeout=5)
    assert len(out) == 1
    assert len(api.requests) == 3


def test_5xx_after_retries_is_error(api):
    api.script = [(500, {})]
    with pytest.raises(LakepullError, match="HTTP 500"):
        breweries.fetch(session(), pages=1, timeout=5)
