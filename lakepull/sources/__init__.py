"""Source registry. Each source module defines NAME, TABLE, COLUMNS and fetch().

No base class yet: extract one after three real sources exist.
"""

from lakepull.errors import LakepullError
from lakepull.sources import breweries

REGISTRY = {m.NAME: m for m in (breweries,)}


def get(name: str):
    try:
        return REGISTRY[name]
    except KeyError:
        raise LakepullError(
            f"unknown source {name!r}. Available: {', '.join(sorted(REGISTRY))}"
        ) from None
