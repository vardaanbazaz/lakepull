"""API keys: where a key goes in a request, where it is kept, and how to find out.

A key lives in the system keychain (via `keyring`, user = the host, for example
api.data.gov.in, so every saved API on that host shares it) or in an environment variable
LAKEPULL_KEY_<NAME> (one API) or LAKEPULL_KEY_<HOST>. Keys stored per API by older versions
are still read and move to the host entry on first use. It is never written to a file by
lakepull, never printed, and `scrub` removes it from any error text that could hold it.
"""

import contextlib
import os
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from lakepull import http
from lakepull.errors import LakepullError, UsageError
from lakepull.redact import scrub

SERVICE = "lakepull"
TIMEOUT = 20.0
MAX_ATTEMPTS = 9
NOT_THIS_PLACE = {400, 401, 403, 422}  # answers that mean "wrong place or wrong key": try the next place
_TOKEN = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


@dataclass(frozen=True)
class Placement:
    place: str  # "header" or "query"
    name: str
    prefix: str = ""  # text before the key in a header, for example "Bearer "

    @property
    def text(self) -> str:
        return f"{self.place}:{self.name}"

    @property
    def words(self) -> str:
        return f"header {self.name}" if self.place == "header" else f"query parameter {self.name}"


# Tried in this order.
CANDIDATES = (
    Placement("header", "Authorization", "Bearer "),
    Placement("header", "X-API-Key"),
    *(Placement("query", n) for n in ("api_key", "api-key", "apikey", "key", "appid", "access_key", "token")),
)


@dataclass(frozen=True)
class Key:
    placement: Placement
    value: str = field(repr=False)
    env: str = ""  # variable name the copy-paste code reads it from


_KEY_WORDS = re.compile(r"authori[sz]ation|authori[sz]ed|api[-_ ]?key|\bkey\b|token", re.I)  # "unauthorized" also contains "authorized"


def answer_wants_key(body: bytes) -> bool:
    """True when the text of a 400 answer says a key, token or authorization is missing (data.gov.in: "Authorization field missing")."""
    return bool(_KEY_WORDS.search(body[:2000].decode("utf-8", "replace")))


def host_of(url: str) -> str:
    """The host a key belongs to: lowercase, no port, no user info. "" when the address has none."""
    return (urlsplit(url.strip()).hostname or "").lower()


def env_var(name: str) -> str:
    return "LAKEPULL_KEY_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper()


def clean_value(value: str) -> str:
    value = value.strip()
    if not value:
        raise LakepullError("the key is empty.")
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise LakepullError("the key contains a line break or control character, so it cannot be right. Copy it again.")
    return value


def parse_key_in(text: str) -> Placement:
    place, sep, name = text.partition(":")
    place, name = place.strip().lower(), name.strip()
    if not sep or place not in ("header", "query") or not _TOKEN.fullmatch(name):
        raise UsageError(f"bad --key-in value (not shown, in case it is a key). Write header:<Name> or query:<name>, for example header:X-API-Key or query:api_key.")
    return Placement(place, name, "Bearer " if place == "header" and name.lower() == "authorization" else "")


def placement_from_saved(text: str | None, prefix: str = "") -> Placement | None:
    place, _, name = (text or "").partition(":")
    return Placement(place, name, prefix or "") if place in ("header", "query") and _TOKEN.fullmatch(name) else None


def apply(key: Key | None, headers: dict, url: str) -> tuple[dict, str]:
    """The headers and address to send: the key added where it goes. Inputs are not changed."""
    if key is None:
        return headers, url
    p = key.placement
    if p.place == "header":
        return {**headers, p.name: p.prefix + key.value}, url
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != p.name]
    return headers, urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode([*pairs, (p.name, key.value)]), parts.fragment))


# ---------- finding where the key goes ----------


class KeyNotAccepted(LakepullError):
    """No place worked (or the search had to stop)."""


@dataclass
class Located:
    placement: Placement
    attempts: int
    tried: list[str]


def request_status(url: str, headers: dict, secret: str | None = None) -> int:
    """One GET, body not read. Only the status comes back. Errors never hold the address or the key."""
    host = urlsplit(url).netloc.rsplit("@", 1)[-1]
    try:
        with contextlib.closing(http.make_session(0)) as session, session.get(url, headers=headers, timeout=TIMEOUT, stream=True, allow_redirects=False) as resp:
            return resp.status_code
    except requests.RequestException as err:
        raise LakepullError(scrub(f"the request failed: {http.net_words(err, host)} Check your internet connection and the address.", secret)) from None


def locate(value: str, url: str, headers: list[tuple[str, str]] = (), send=request_status, max_attempts: int = MAX_ATTEMPTS) -> Located:
    """Try the usual places for a key, in order, until one is answered with success. At most `max_attempts` requests."""
    base = {"Accept": "application/json", **{n: v for n, v in headers if n.lower() != "user-agent"}}
    tried: list[str] = []
    for p in CANDIDATES[:max_attempts]:
        hdrs, address = apply(Key(p, value), base, url)
        status = send(address, hdrs)
        tried.append(f"{p.words} ({status})")
        if 200 <= status < 300:
            return Located(p, len(tried), tried)
        if status not in NOT_THIS_PLACE:
            raise KeyNotAccepted(
                f"stopped looking for where the key goes: the server answered {status} to the {p.words} attempt, which says nothing about the key. "
                f"Tried so far: {', '.join(tried)}. Try again later, or say where it goes with --key-in header:<Name> or query:<name>."
            )
    raise KeyNotAccepted(
        f"the server refused the key in all {len(tried)} places lakepull tries: {', '.join(tried)}. "
        "Either the key is wrong, or this API wants it somewhere else. Check the API's documentation, then say where it goes with "
        "--key-in header:<Name> or query:<name>."
    )


# ---------- keychain and environment ----------


@dataclass(frozen=True)
class Backend:
    usable: bool
    name: str  # plain name, then the library's name for it
    problem: str = ""  # why it cannot be used


_NICE = {"SecretService": "Secret Service (GNOME Keyring / KWallet)", "kwallet": "KDE Wallet", "macOS": "macOS Keychain", "Windows": "Windows Credential Locker"}


def backend() -> Backend:
    """The keychain this machine would use, and whether it really answers."""
    try:
        import keyring

        kr = keyring.get_keyring()
    except Exception as err:  # noqa: BLE001 - any failure here means "no keychain"
        return Backend(False, "none", f"the keyring library could not start ({type(err).__name__})")
    ident = f"{type(kr).__module__}.{type(kr).__name__}"
    nice = next((v for k, v in _NICE.items() if k in ident), None)
    name = f"{nice} [{ident}]" if nice else ident
    if ident.startswith("keyring.backends.fail.") or ident.startswith("keyring.backends.null."):
        return Backend(False, name, "this machine has no keychain service (for example no desktop session, or a server without a secret service)")
    try:
        kr.get_password(SERVICE, "__lakepull_check__")
    except Exception as err:  # noqa: BLE001
        return Backend(False, name, f"the keychain did not answer ({type(err).__name__}: {str(err)[:100]})")
    return Backend(True, name)


@dataclass(frozen=True)
class Found:
    value: str = field(repr=False)
    source: str  # plain words
    host: str = ""
    shared: bool = False  # True when it is the key kept for the whole host, not for this API alone

    @property
    def reuse_note(self) -> str:
        return f"Using your saved key for {self.host}." if self.shared else ""


def get(name: str, host: str = "") -> Found | None:
    """The key of an API: its own environment variable, the host's variable, then the keychain (the API's old entry, then the host's)."""
    var = env_var(name)
    if value := os.environ.get(var, "").strip():
        return Found(value, f"environment variable {var}", host)
    if host and (value := os.environ.get(hvar := env_var(host), "").strip()):
        return Found(value, f"environment variable {hvar}", host, True)
    try:
        import keyring

        own = keyring.get_password(SERVICE, name)
        shared = keyring.get_password(SERVICE, host) if host else None
        if own and host and shared in (None, own):  # an old per-API key: move it to the host entry
            with contextlib.suppress(Exception):
                if shared is None:
                    keyring.set_password(SERVICE, host, own)
                keyring.delete_password(SERVICE, name)
            return Found(own, "system keychain", host, True)
        if own:  # differs from the host's: it was set for this API alone, keep using it
            return Found(own, "system keychain", host)
        return Found(shared, "system keychain", host, True) if shared else None
    except Exception:  # noqa: BLE001 - a broken keychain is reported by `backend()`, not here
        return None


@dataclass(frozen=True)
class Stored:
    where: str  # "keychain" or "env"
    backend: Backend
    env: str = ""
    reason: str = ""


def store(name: str, value: str) -> Stored:
    """Keep the key in the keychain under `name` (a host). With no working keychain nothing is stored and the result says to use the variable."""
    b = backend()
    if b.usable:
        try:
            import keyring

            keyring.set_password(SERVICE, name, value)
            return Stored("keychain", b)
        except Exception as err:  # noqa: BLE001
            b = Backend(False, b.name, f"the keychain refused to store it ({type(err).__name__}: {scrub(str(err)[:100], value)})")
    return Stored("env", b, env_var(name), b.problem)


def remove(name: str) -> bool:
    """Delete the keychain entry. False when there was none (or no keychain)."""
    try:
        import keyring

        if keyring.get_password(SERVICE, name) is None:
            return False
        keyring.delete_password(SERVICE, name)
        return True
    except Exception:  # noqa: BLE001
        return False
