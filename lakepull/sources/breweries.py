"""OpenBreweryDB: https://openbrewerydb.org/documentation (no auth, page/per_page)."""

import logging

from lakepull import http
from lakepull.errors import LakepullError
from lakepull.schema import Column

logger = logging.getLogger(__name__)

NAME = "breweries"
TABLE = "breweries"
URL = "https://api.openbrewerydb.org/v1/breweries"
PER_PAGE = 50

COLUMNS = [
    Column("id", "VARCHAR", primary_key=True),
    Column("name", "VARCHAR"),
    Column("brewery_type", "VARCHAR"),
    Column("address_1", "VARCHAR"),
    Column("address_2", "VARCHAR"),
    Column("address_3", "VARCHAR"),
    Column("city", "VARCHAR"),
    Column("state_province", "VARCHAR"),
    Column("postal_code", "VARCHAR"),
    Column("country", "VARCHAR"),
    Column("longitude", "DOUBLE"),
    Column("latitude", "DOUBLE"),
    Column("phone", "VARCHAR"),
    Column("website_url", "VARCHAR"),
    Column("state", "VARCHAR"),
    Column("street", "VARCHAR"),
]


def fetch(session, pages: int, timeout: float) -> list[dict]:
    """Fetch up to `pages` pages. Stops early on an empty page."""
    records: list[dict] = []
    for page in range(1, pages + 1):
        data = http.get_json(session, URL, {"page": page, "per_page": PER_PAGE}, timeout)
        if not isinstance(data, list):
            raise LakepullError(
                f"expected a JSON list from {URL} page {page}, got {type(data).__name__}: "
                f"{str(data)[:200]}"
            )
        logger.info("page %d: %d records", page, len(data))
        if not data:
            break
        records.extend(data)
    return records
