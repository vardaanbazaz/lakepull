"""One ordered column list per source drives DDL, INSERT, UPDATE and coercion."""

import re
from typing import Any, NamedTuple

from lakepull.errors import LakepullError


class Column(NamedTuple):
    name: str
    sql_type: str
    primary_key: bool = False


INGESTED_AT = Column("ingested_at", "TIMESTAMPTZ")

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")


def ident(name: str) -> str:
    """Validate, then double-quote an SQL identifier."""
    if not _IDENT.fullmatch(name):
        raise LakepullError(f"invalid SQL identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def ddl_columns(columns: list[Column]) -> list[Column]:
    return [*columns, INGESTED_AT]


def primary_key(columns: list[Column]) -> str:
    pks = [c.name for c in columns if c.primary_key]
    if len(pks) != 1:
        raise LakepullError(f"schema needs exactly one primary key, got {pks}")
    return pks[0]


def build_ddl(table: str, columns: list[Column]) -> str:
    cols = ",\n  ".join(
        f"{ident(c.name)} {c.sql_type}{' PRIMARY KEY' if c.primary_key else ''}"
        for c in ddl_columns(columns)
    )
    return f"CREATE TABLE IF NOT EXISTS {ident(table)} (\n  {cols}\n)"


def insert_columns(columns: list[Column]) -> list[str]:
    return [c.name for c in ddl_columns(columns)]


def update_columns(columns: list[Column]) -> list[str]:
    return [c.name for c in ddl_columns(columns) if not c.primary_key]


def coerce(value: Any, sql_type: str) -> Any:
    """Coerce one raw API value by its column's SQL type. Bad values become None."""
    if value is None:
        return None
    if sql_type == "DOUBLE":
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text or None
