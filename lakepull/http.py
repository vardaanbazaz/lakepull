import socket

import requests
import urllib3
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


def causes(err: Exception):
    """The error and what it wraps. requests hides the real cause behind urllib3 retry errors."""
    stack, seen = [err], set()
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        inner = [e.__cause__, e.__context__, getattr(e, "reason", None), *(a for a in e.args if isinstance(a, BaseException))]
        stack.extend(x for x in inner if isinstance(x, BaseException))


def root_cause(err: Exception) -> str:
    """The innermost error (e.g. 'Connection refused'), which never carries the address."""
    inner = [e for e in causes(err) if type(e).__module__.split(".")[0] not in ("requests", "urllib3")]
    return f"{type(inner[-1]).__name__}: {inner[-1]}"[:200] if inner else "the server could not be reached"


def classify(err: Exception) -> str:
    if isinstance(err, requests.exceptions.SSLError):
        return "ssl"
    chain = list(causes(err))
    # DNS first: urllib3's NameResolutionError is (oddly) a kind of timeout error.
    if any(isinstance(e, (socket.gaierror, urllib3.exceptions.NameResolutionError)) for e in chain):
        return "dns"
    # Not urllib3's TimeoutError: its NewConnectionError ("refused") is a subclass of it.
    if any(isinstance(e, (requests.Timeout, TimeoutError, urllib3.exceptions.ReadTimeoutError)) for e in chain):
        return "timeout"  # TimeoutError is socket.timeout
    # A refused connection (nothing listens) is "connection"; one that was made and then cut is "dropped".
    if not any(isinstance(e, ConnectionRefusedError) for e in chain) and any(
        isinstance(e, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, urllib3.exceptions.ProtocolError, requests.exceptions.ChunkedEncodingError)) for e in chain
    ):
        return "dropped"
    text = str(err).lower()
    if any(p in text for p in ("name or service not known", "failed to resolve", "nodename nor servname", "getaddrinfo failed", "name resolution")):
        return "dns"
    return "connection"


def net_words(err: Exception, host: str) -> str:
    """One plain sentence for a network failure, never holding the address (it could hold a key). A drop is not a timeout."""
    return {
        "timeout": f"{host} did not answer in time.",
        "dropped": f"{host} dropped the connection before answering (it hung up; it was not slow).",
        "dns": f"the name {host} could not be found (DNS failed).",
        "ssl": f"the secure connection to {host} failed (its certificate could not be trusted).",
    }.get(classify(err), f"could not connect to {host} (refused or unreachable).")
