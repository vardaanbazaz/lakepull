"""Column definitions, name cleaning, type guessing and value coercion."""

import json
import re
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


def kind(sql_type: str) -> str:
    t = sql_type.upper()
    if t.startswith(_FLOAT_TYPES):
        return "float"
    if t.startswith(_INT_TYPES):
        return "int"
    if t == "BOOLEAN":
        return "bool"
    return "text"


def infer_type(values) -> str:
    """Column type for a set of JSON values: BIGINT, DOUBLE, BOOLEAN, else VARCHAR (text or JSON)."""
    seen = {type(v) for v in values if v is not None}
    if seen == {int} or seen == {int, float} or seen == {float}:
        return "BIGINT" if seen == {int} else "DOUBLE"
    if seen == {bool}:
        return "BOOLEAN"
    return "VARCHAR"


def build_ddl(table: str, columns: list[Column]) -> str:
    cols = ",\n  ".join(
        f"{ident(c.name)} {c.sql_type}{' PRIMARY KEY' if c.primary_key else ''}" for c in columns
    )
    return f"CREATE TABLE IF NOT EXISTS {ident(table)} (\n  {cols}\n)"


def coerce(value: Any, sql_type: str) -> Any:
    """Coerce one raw API value to its column's type. Raises ValueError when it does not fit."""
    if value is None:
        return None
    k = kind(sql_type)
    if k == "text":
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value).strip() or None
    if isinstance(value, (dict, list)):
        raise ValueError("nested value")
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
    if text == "":
        return None
    number = float(text)  # ValueError when it is not a number
    if k == "float":
        return number
    if not number.is_integer():
        raise ValueError("not a whole number")
    return int(number)
