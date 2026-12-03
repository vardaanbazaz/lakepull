import logging
from typing import NamedTuple

from lakepull.schema import Column, coerce, primary_key

logger = logging.getLogger(__name__)


class Transformed(NamedTuple):
    rows: list[tuple]
    dropped_no_id: int
    duplicates: int
    ignored_fields: list[str]


def transform(raw: list[dict], columns: list[Column]) -> Transformed:
    """Raw records -> row tuples in schema order. Last record wins per id."""
    pk = primary_key(columns)
    known = {c.name for c in columns}
    by_id: dict[str, tuple] = {}
    dropped = duplicates = 0
    ignored: set[str] = set()

    for rec in raw:
        ignored.update(k for k in rec if k not in known)
        row = tuple(coerce(rec.get(c.name), c.sql_type) for c in columns)
        key = row[[c.name for c in columns].index(pk)]
        if key is None:
            dropped += 1
            continue
        if key in by_id:
            duplicates += 1
        by_id[key] = row

    result = Transformed(list(by_id.values()), dropped, duplicates, sorted(ignored))
    if dropped:
        logger.warning("dropped %d record(s) with no %s", dropped, pk)
    if duplicates:
        logger.warning("collapsed %d duplicate %s value(s) within the batch", duplicates, pk)
    if ignored:
        logger.warning("ignored new/unknown API fields: %s", ", ".join(result.ignored_fields))
    return result
