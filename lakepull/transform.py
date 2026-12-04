"""Raw API records -> flat rows. One level of nesting becomes columns; anything deeper is JSON text."""

import hashlib
import json
from typing import Any, NamedTuple

from lakepull.errors import LakepullError
from lakepull.schema import HASH_COLUMN, RESERVED, Column, coerce, date_note, date_order, infer_type, is_number, kind, sanitize_name


class Transformed(NamedTuple):
    columns: list[Column]  # columns present in this batch, key first
    rows: list[tuple]
    dropped_no_key: int
    not_objects: int
    duplicates: int
    widened: dict[str, tuple[str, str]]  # column -> (old type, the value that did not fit): now VARCHAR
    notes: list[str]  # plain sentences for the user (a date column kept as text, and why)
    made_double: dict[str, str] = {}  # column -> the decimal value that did not fit: whole-number column now DOUBLE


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


def transform(raw: list, keys: list[str] | str | None, existing: dict[str, str], dates: str = "") -> Transformed:
    """`keys`: the primary-key column(s) (one id column, or the --match fields), or None to use a hash of the whole record.

    `existing`: column -> type of the table already in the database ({} if none). Its types win,
    except that a column whose value does not fit becomes VARCHAR (reported in `widened`): no value is ever lost.
    Only columns present in this batch are returned, so a field the API stopped sending never
    overwrites old values with NULL. Last record wins per key. A record with no value in any key column is dropped.
    """
    keys = [keys] if isinstance(keys, str) else keys
    flats: list[dict] = []
    hashes: list[str | None] = []
    not_objects = 0
    for rec in raw:
        if not isinstance(rec, dict):
            not_objects += 1
            continue
        flats.append(flatten(rec))
        hashes.append(record_hash(rec) if not keys else None)

    key_names = list(keys) if keys else [HASH_COLUMN]
    names: list[str] = list(key_names)
    for flat in flats:
        names.extend(n for n in flat if n not in names)
    if not keys:
        for flat, h in zip(flats, hashes):
            flat[HASH_COLUMN] = h

    values = {n: [f.get(n) for f in flats] for n in names}
    # An API writes all its dates one way: one column with a day above 12 settles the order for the others.
    day_first = any(kind(t) == "time" for t in existing.values()) or any(date_order(values[n]) == "day" for n in names if n not in existing)
    types, notes = {}, []
    for n in names:
        if existing.get(n):
            types[n] = existing[n]
        elif n == HASH_COLUMN:
            types[n] = "VARCHAR"
        else:
            types[n] = infer_type(values[n], day_first, n, dates)
            if types[n] == "VARCHAR" and (note := date_note(n, values[n], day_first, dates)):
                notes.append(note)
    columns = [Column(n, types[n], primary_key=(n in key_names)) for n in names]

    widened: dict[str, tuple[str, str]] = {}
    made_double: dict[str, str] = {}
    for i, c in enumerate(columns):
        orig = c.sql_type
        for flat in flats:
            while True:
                try:
                    coerce(flat.get(c.name), c.sql_type, dates)
                    break
                except ValueError:
                    value = flat.get(c.name)
                    if c.primary_key:
                        raise LakepullError(
                            f"the key column {c.name!r} is {c.sql_type} but a record has the value {value!r}, "
                            "and a key column's type cannot be changed"
                        ) from None
                    if kind(c.sql_type) == "int" and is_number(value):  # a decimal in a whole-number column: DOUBLE, not text
                        made_double[c.name] = repr(value)
                        columns[i] = c = Column(c.name, "DOUBLE")
                        continue
                    widened[c.name] = (orig, repr(value))
                    made_double.pop(c.name, None)
                    columns[i] = c = Column(c.name, "VARCHAR")
                    break
            if c.sql_type == "VARCHAR":
                break

    by_key: dict[Any, tuple] = {}
    dropped = duplicates = 0
    width = len(key_names)
    for flat in flats:
        row = tuple(coerce(flat.get(c.name), c.sql_type, dates) for c in columns)
        if any(v is None for v in row[:width]):
            dropped += 1
            continue
        k = row[:width]
        if k in by_key:
            duplicates += 1
        by_key[k] = row
    return Transformed(columns, list(by_key.values()), dropped, not_objects, duplicates, widened, notes, made_double)
