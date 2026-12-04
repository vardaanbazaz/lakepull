"""Raw API records -> flat rows. One level of nesting becomes columns; anything deeper is JSON text."""

import hashlib
import json
from typing import Any, NamedTuple

from lakepull.errors import LakepullError
from lakepull.schema import HASH_COLUMN, RESERVED, Column, coerce, infer_type, sanitize_name


class Transformed(NamedTuple):
    columns: list[Column]  # columns present in this batch, key first
    rows: list[tuple]
    dropped_no_key: int
    not_objects: int
    duplicates: int
    widened: dict[str, tuple[str, str]]  # column -> (old type, the value that did not fit): now VARCHAR


def unique_name(key: str, taken) -> str:
    """Clean column name for an API field that is not in `taken` and not one of lakepull's own columns."""
    base = name = sanitize_name(key)
    n = 2
    while name in taken or name in RESERVED:
        name, n = f"{base[:58]}_{n}", n + 1
    return name


def flatten(rec: dict) -> dict[str, Any]:
    """{"address": {"city": "x"}} -> {"address_city": "x"}. Deeper dicts and lists stay as values (stored as JSON)."""
    out: dict[str, Any] = {}
    for key, value in rec.items():
        if isinstance(value, dict) and value:
            for sub, inner in value.items():
                out[unique_name(f"{key}_{sub}", out)] = inner
        else:
            out[unique_name(key, out)] = value
    return out


def record_hash(rec: dict) -> str:
    text = json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def transform(raw: list, key: str | None, existing: dict[str, str]) -> Transformed:
    """`key`: the primary-key column, or None to use a hash of the whole record.

    `existing`: column -> type of the table already in the database ({} if none). Its types win,
    except that a column whose value does not fit becomes VARCHAR (reported in `widened`): no value is ever lost.
    Only columns present in this batch are returned, so a field the API stopped sending never
    overwrites old values with NULL. Last record wins per key.
    """
    flats: list[dict] = []
    hashes: list[str | None] = []
    not_objects = 0
    for rec in raw:
        if not isinstance(rec, dict):
            not_objects += 1
            continue
        flats.append(flatten(rec))
        hashes.append(record_hash(rec) if key is None else None)

    key_name = key or HASH_COLUMN
    names: list[str] = [key_name]
    for flat in flats:
        names.extend(n for n in flat if n not in names)
    if key is None:
        for flat, h in zip(flats, hashes):
            flat[HASH_COLUMN] = h

    types = {n: existing.get(n) or ("VARCHAR" if n == HASH_COLUMN else infer_type(f.get(n) for f in flats)) for n in names}
    columns = [Column(n, types[n], primary_key=(n == key_name)) for n in names]

    widened: dict[str, tuple[str, str]] = {}
    for i, c in enumerate(columns):
        for flat in flats:
            try:
                coerce(flat.get(c.name), c.sql_type)
            except ValueError:
                if c.primary_key:
                    raise LakepullError(
                        f"the key column {c.name!r} is {c.sql_type} but a record has the value {flat.get(c.name)!r}, "
                        "and a key column's type cannot be changed"
                    ) from None
                widened[c.name] = (c.sql_type, repr(flat.get(c.name)))
                columns[i] = c = Column(c.name, "VARCHAR")
                break

    by_key: dict[Any, tuple] = {}
    dropped = duplicates = 0
    for flat in flats:
        row = tuple(coerce(flat.get(c.name), c.sql_type) for c in columns)
        if row[0] is None:
            dropped += 1
            continue
        if row[0] in by_key:
            duplicates += 1
        by_key[row[0]] = row
    return Transformed(columns, list(by_key.values()), dropped, not_objects, duplicates, widened)
