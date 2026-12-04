import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = "lakepull/0.1 (+https://github.com/vardaanbazaz/lakepull)"


def make_session(max_retries: int, backoff: float = 0.5) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=max_retries,
        backoff_factor=backoff,
        status_forcelist=[500, 502, 503, 504],  # not 429: the caller decides
        allowed_methods=["GET"],
        raise_on_status=False,
        respect_retry_after_header=False,  # urllib3 would otherwise retry a 429 by itself and sleep out any Retry-After
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers["User-Agent"] = USER_AGENT
    return session

