"""Column definitions, name cleaning, type guessing and value coercion."""

import json
import re
from datetime import datetime
from typing import Any, NamedTuple

from lakepull.errors import LakepullError


class Column(NamedTuple):
    name: str
    sql_type: str
    primary_key: bool = False


INGESTED_AT = Column("ingested_at", "TIMESTAMPTZ")
HASH_COLUMN = "record_hash"
RESERVED = {INGESTED_AT.name, HASH_COLUMN}  # lakepull's own columns; API fields never take these names

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_INT_TYPES = ("BIGINT", "INTEGER", "SMALLINT", "TINYINT", "HUGEINT", "UBIGINT", "UINTEGER", "USMALLINT", "UTINYINT")
_FLOAT_TYPES = ("DOUBLE", "FLOAT", "REAL", "DECIMAL")


def ident(name: str) -> str:
    """Validate, then double-quote an SQL identifier."""
    if not _IDENT.fullmatch(name):
        raise LakepullError(f"invalid SQL identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def sanitize_name(key: str) -> str:
    """API field name -> safe lowercase column name ('Brand Name' -> 'brand_name')."""
    name = re.sub(r"[^a-z0-9_]+", "_", str(key).lower())
    name = re.sub(r"_{2,}", "_", name)
    if not name.strip("_"):
        name = "field"
    if name[0].isdigit():
        name = "f_" + name
    return name[:63]


# Words APIs use for "no value". They become NULL in number, boolean and date columns; a text column keeps them as written.
MISSING = {"", "na", "n/a", "-", "--", "null", "none"}
_WHOLE = re.compile(r"-?(0|[1-9][0-9]*)")
_DECIMAL = re.compile(r"-?(0|[1-9][0-9]*)\.[0-9]+")
# DD-MM-YYYY or DD/MM/YYYY, optional HH:MM or HH:MM:SS. Day first only: lakepull never guesses month first.
_DATE = re.compile(r"(\d{1,2})([-/])(\d{1,2})\2(\d{4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?")
TIME_TYPE = "TIMESTAMP"
# A column with one of these as a whole part of its name (split on _ - space and camelCase) holds codes: digit-only text stays text.
ID_WORDS = frozenset({"id", "code", "pin", "pincode", "zip", "phone", "mobile", "contact", "account", "aadhaar", "ifsc", "uid",
                      # run-together names that cannot be split into parts
                      "userid", "mobileno", "phoneno", "contactno", "accountno", "regno", "rollno", "pinno", "aadhaarno", "empid", "custid"})
_NAME_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
DATE_ORDERS = ("day-first", "month-first")


def looks_like_id(name: str) -> bool:
    return any(p.lower() in ID_WORDS for p in _NAME_PART.findall(name))  # stationId, station_id, pin_code; not paid, valid, shipping


def is_number(value: Any) -> bool:
    """True for a number, or text that is one ("4.5"); not for a boolean, a missing-value word or anything else."""
    if isinstance(value, bool) or is_missing(value) or isinstance(value, (dict, list)):
        return False
    try:
        float(str(value).strip())
    except ValueError:
        return False
    return True


def is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in MISSING)


def kind(sql_type: str) -> str:
    t = sql_type.upper()
    if t == TIME_TYPE:
        return "time"
    if t.startswith(_FLOAT_TYPES):
        return "float"
    if t.startswith(_INT_TYPES):
        return "int"
    if t == "BOOLEAN":
        return "bool"
    return "text"


def _date_parts(text: str, month_first: bool = False):
    """(first number, second number, datetime or None) for a DD-MM-YYYY style text (MM-DD-YYYY when `month_first`), None when it is not shaped like one."""
    m = _DATE.fullmatch(text.strip())
    if not m:
        return None
    d, _, mo, y, hh, mi, ss = m.groups()
    first, second = int(d), int(mo)
    if month_first:
        d, mo = mo, d
    try:
        when = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0))
    except ValueError:
        when = None  # impossible as day-first (month 13, day 31 of a short month, hour 25 ...)
    return first, second, when


def date_order(values) -> str:
    """How the dates among `values` read. "day": first number above 12 somewhere. "month": second number above 12.
    "unclear": every value would fit either order. "mixed": both orders are proven. "" : not (all) dates."""
    texts = [v for v in values if not is_missing(v)]
    parts = [_date_parts(t) if isinstance(t, str) else None for t in texts]
    if not texts or any(p is None for p in parts):
        return ""
    first, second = any(p[0] > 12 for p in parts), any(p[1] > 12 for p in parts)
    return "mixed" if first and second else "day" if first else "month" if second else "unclear"


def date_note(name: str, values, day_first: bool, dates: str = "") -> str:
    """Why a text column that looks like dates was not made a TIMESTAMP ("" when it is not date-like)."""
    order = date_order(values)
    if not order:
        return ""
    if dates:
        return f"Column {name} looks like dates but some values are not valid {dates} dates (the order set with --dates), so it was kept as text."
    if order == "unclear" and not day_first:
        return (f"Column {name} looks like dates (DD-MM-YYYY?) but was kept as text: every value could be day-first or month-first "
                "(no day above 12 in the values seen, and no other date column proves the order). Fetch more pages (--pages) to settle it.")
    if order == "month":
        return f"Column {name} looks like dates written month first (a second number above 12), which lakepull does not convert, so it was kept as text."
    if order == "mixed":
        return f"Column {name} looks like dates but some are day-first and some month-first, so it was kept as text."
    return f"Column {name} looks like dates but some values are not valid day-first dates, so it was kept as text."


def infer_type(values, day_first: bool = False, name: str = "", dates: str = "") -> str:
    """Column type for a set of values: BIGINT, DOUBLE, BOOLEAN, TIMESTAMP, else VARCHAR (text or JSON).

    Missing-value words (NA, N/A, -, null, ...) are ignored. Numbers written as text ("19", "4.5") count as numbers,
    unless they have a leading zero or are too big (they are codes or ids then). Dates are TIMESTAMP only when
    every value is a valid day-first date and the order is proven: a day above 12 in this column, or `day_first`
    (another date column of the same API proved it).
    """
    vals = [v for v in values if not is_missing(v)]
    seen = {type(v) for v in vals}
    if seen == {int} or seen == {int, float} or seen == {float}:
        return "BIGINT" if seen == {int} else "DOUBLE"
    if seen == {bool}:
        return "BOOLEAN"
    if vals and seen == {str}:
        texts = [v.strip() for v in vals]
        if looks_like_id(name):
            return "VARCHAR"
        if all(_WHOLE.fullmatch(t) and abs(int(t)) < 2**63 for t in texts):
            return "BIGINT"
        if all(_WHOLE.fullmatch(t) or _DECIMAL.fullmatch(t) for t in texts) and not any(len(t.lstrip("-")) > 15 for t in texts):
            return "DOUBLE"
        order = date_order(texts)
        if dates and order:  # the order was told: no guessing, every value must be valid in it
            if all(_date_parts(t, dates == "month-first")[2] for t in texts):
                return TIME_TYPE
        elif order == "day" or (order == "unclear" and day_first):
            if all(_date_parts(t)[2] for t in texts):
                return TIME_TYPE
    return "VARCHAR"


def build_ddl(table: str, columns: list[Column]) -> str:
    pk = [c for c in columns if c.primary_key]
    inline = len(pk) == 1
    parts = [f"{ident(c.name)} {c.sql_type}{' PRIMARY KEY' if inline and c.primary_key else ''}" for c in columns]
    if len(pk) > 1:
        parts.append(f"PRIMARY KEY ({', '.join(ident(c.name) for c in pk)})")
    cols = ",\n  ".join(parts)
    return f"CREATE TABLE IF NOT EXISTS {ident(table)} (\n  {cols}\n)"


def coerce(value: Any, sql_type: str, dates: str = "") -> Any:
    """Coerce one raw API value to its column's type. Raises ValueError when it does not fit."""
    k = kind(sql_type)
    if value is None or (k != "text" and is_missing(value)):
        return None
    if k == "text":
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value).strip() or None
    if isinstance(value, (dict, list)):
        raise ValueError("nested value")
    if k == "time":
        parts = _date_parts(value, dates == "month-first") if isinstance(value, str) else None
        if not parts or parts[2] is None:
            raise ValueError("not a day-first date")
        return parts[2]
    if k == "bool":
        if isinstance(value, bool):
            return value
        if str(value).strip().lower() in ("true", "false"):
            return str(value).strip().lower() == "true"
        raise ValueError("not a boolean")
    if isinstance(value, bool):
        raise ValueError("boolean in a number column")
    if k == "int" and isinstance(value, int):
        return value  # no float round trip: big ids stay exact
    text = str(value).strip()
    if k == "int" and _WHOLE.fullmatch(text):
        return int(text)  # exact for long whole numbers written as text
    number = float(text)  # ValueError when it is not a number
    if k == "float":
        return number
    if not number.is_integer():
        raise ValueError("not a whole number")
    return int(number)
