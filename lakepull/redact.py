"""Keep secrets out of reports, JSON output and code snippets.

Name-based only: a value is hidden when its header/parameter NAME looks secret.
A key pasted into some harmless-looking name (e.g. `--header "X-Foo: sk_live_..."`) is not caught.
"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MASK = "***"

# Header and query-parameter names. Broad on purpose: a false positive only shows "***".
_NAME = re.compile(r"authorization|cookie|key|token|secret|passw|credential|signature", re.I)
# Field names inside API responses. Narrow, so `keys_url` or `author` are not hidden.
_FIELD = re.compile(
    r"^(api_?key|access_?token|refresh_?token|id_?token|token|secret|client_secret|password|passwd|authorization)$"
    r"|_(token|secret|password)$",
    re.I,
)


def looks_secret_name(name: str) -> bool:
    return bool(_NAME.search(name))


def looks_secret_field(name: str) -> bool:
    return bool(_FIELD.search(name))


def mask_headers(headers: dict[str, str]) -> dict[str, str]:
    return {n: (MASK if looks_secret_name(n) else v) for n, v in headers.items()}


def mask_url(url: str) -> str:
    """Hide a password in the address and the values of secret-looking query parameters."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    hide_query = any(looks_secret_name(k) for k, _ in pairs)
    hide_user = "@" in parts.netloc
    if not (hide_query or hide_user):
        return url
    netloc = f"{MASK}@{parts.netloc.rsplit('@', 1)[1]}" if hide_user else parts.netloc
    query = urlencode([(k, MASK if looks_secret_name(k) else v) for k, v in pairs], safe="*")
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def split_secret_params(url: str) -> tuple[str, list[str]]:
    """Return the address without secret-looking query parameters, and their names."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    secret = [k for k, _ in pairs if looks_secret_name(k)]
    if not secret:
        return url, []
    keep = [(k, v) for k, v in pairs if not looks_secret_name(k)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(keep), parts.fragment)), secret
