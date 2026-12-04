"""Keep secrets out of reports, JSON output and code snippets.

A value is hidden when its header/parameter NAME looks secret, or the VALUE looks like a key
(known prefixes such as sk_ / ghp_ / AKIA / Bearer, or 32+ unbroken letters and digits).
A short or oddly shaped secret under a harmless name is still not caught.
"""

import re
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

MASK = "***"

# Header and query-parameter names. Broad on purpose: a false positive only shows "***".
_NAME = re.compile(r"authorization|cookie|api-key|key|token|secret|passw|credential|signature|app_?id", re.I)
# Field names inside API responses. Narrow, so `keys_url` or `author` are not hidden.
_FIELD = re.compile(
    r"^(api_?key|access_?token|refresh_?token|id_?token|token|secret|client_secret|password|passwd|authorization)$"
    r"|_(token|secret|password)$",
    re.I,
)


# Values that look like keys whatever they are called: well-known prefixes, or one long
# unbroken run of letters and digits (no hyphen, so UUIDs are not caught).
_PREFIX = re.compile(r"(sk_|pk_|rk_|gh[pousr]_|github_pat_|xox[abprs]-|AKIA[0-9A-Z]{8}|(?i:bearer|basic)\s+\S)")
_LONG = re.compile(r"(?=[A-Za-z0-9_+/=]*[A-Za-z])(?=[A-Za-z0-9_+/=]*\d)[A-Za-z0-9_+/=]{32,}")


def looks_secret_name(name: str) -> bool:
    return bool(_NAME.search(name))


def looks_secret_value(value: str) -> bool:
    value = value.strip()
    return bool(_PREFIX.match(value) or _LONG.fullmatch(value))


def is_secret(name: str, value: str) -> bool:
    """Hide it when the name OR the value looks secret."""
    return looks_secret_name(name) or looks_secret_value(value)


def looks_secret_field(name: str) -> bool:
    return bool(_FIELD.search(name))


def mask_headers(headers: dict[str, str]) -> dict[str, str]:
    return {n: (MASK if is_secret(n, v) else v) for n, v in headers.items()}


def mask_url(url: str) -> str:
    """Hide a password in the address and the values of secret-looking query parameters."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    hide_query = any(is_secret(k, v) for k, v in pairs)
    hide_user = "@" in parts.netloc
    if not (hide_query or hide_user):
        return url
    netloc = f"{MASK}@{parts.netloc.rsplit('@', 1)[1]}" if hide_user else parts.netloc
    query = urlencode([(k, MASK if is_secret(k, v) else v) for k, v in pairs], safe="*")
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def split_secret_params(url: str) -> tuple[str, list[str]]:
    """Return the address without secret-looking query parameters, and their names."""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    secret = [k for k, v in pairs if is_secret(k, v)]
    if not secret:
        return url, []
    keep = [(k, v) for k, v in pairs if not is_secret(k, v)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(keep), parts.fragment)), secret


def scrub(text: str, *secrets: str | None) -> str:
    """Replace every known secret value (also in its URL-encoded forms) with the mask."""
    for s in secrets:
        if s:
            for form in {s, quote(s), quote(s, safe=""), quote_plus(s)}:
                text = text.replace(form, MASK)
    return text
