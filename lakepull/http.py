import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from lakepull.errors import LakepullError

USER_AGENT = "lakepull/0.1 (+https://github.com/vardaanbazaz/lakepull)"


def make_session(max_retries: int, backoff: float = 0.5) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=max_retries,
        backoff_factor=backoff,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers["User-Agent"] = USER_AGENT
    return session


def get_json(session: requests.Session, url: str, params: dict, timeout: float):
    try:
        resp = session.get(url, params=params, timeout=timeout)
    except requests.RequestException as err:
        raise LakepullError(f"request to {url} failed: {err}") from err
    if resp.status_code == 403:
        raise LakepullError(
            f"403 Forbidden from {url}. The API refused the request: it may "
            "require an API key, block this client, or be rate limiting you."
        )
    if not resp.ok:
        raise LakepullError(f"HTTP {resp.status_code} from {url} (after retries)")
    try:
        return resp.json()
    except ValueError as err:
        raise LakepullError(f"response from {url} is not valid JSON") from err
