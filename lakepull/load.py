import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import duckdb

from lakepull import schema
from lakepull.schema import INGESTED_AT, Column


class Loaded(NamedTuple):
    new: int
    updated: int
    parquet: Path | None


class TableInfo(NamedTuple):
    columns: dict[str, str]  # column -> type, in table order
    key: str | None  # the primary-key column, when the key is one column
    keys: tuple[str, ...] = ()  # every primary-key column ("record_hash", "id", or the --match fields)


def parquet_path(lake_dir: Path, source: str, now: datetime) -> Path:
    """Hive-partitioned by UTC date; timestamp plus random id keeps names unique."""
    part = lake_dir / source / f"year={now:%Y}" / f"month={now:%m}" / f"day={now:%d}"
    return part / f"batch_{now:%Y%m%d_%H%M%S}_{secrets.token_hex(4)}.parquet"


def inspect(db_path: Path, table: str) -> TableInfo | None:
    """Columns and primary key of `table`, or None when the database or table does not exist."""
    if not db_path.is_file():
        return None
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        try:
            rows = con.execute("SELECT name, type, pk FROM pragma_table_info(?) ORDER BY cid", [table]).fetchall()
        except duckdb.CatalogException:
            return None
        cols = [(n, t) for n, t, _ in rows]
        if not cols:
            return None
        pk_cols = [n for n, _, is_pk in rows if is_pk]
        if len(pk_cols) > 1:  # the table order of a composite key may differ from the key order
            pk_cols = con.execute(
                "SELECT constraint_column_names FROM duckdb_constraints() "
                "WHERE schema_name = 'main' AND table_name = ? AND constraint_type = 'PRIMARY KEY'",
                [table],
            ).fetchone()[0]
    finally:
        con.close()
    keys = tuple(pk_cols)
    return TableInfo(dict(cols), keys[0] if len(keys) == 1 else None, keys)


def upsert(
    db_path: Path,
    lake_dir: Path,
    source: str,
    table: str,
    columns: list[Column],
    rows: list[tuple],
) -> Loaded:
    """Upsert rows (already de-duplicated on the key) and write the same rows to Parquet.

    `columns` are the columns the rows have, key column(s) first (flagged primary_key). The table is created if missing and gets
    any columns it lacks. Insert and Parquet write share one transaction, so a failed Parquet
    write rolls back the DB.
    """
    now = datetime.now(timezone.utc)
    tbl = schema.ident(table)
    names = [c.name for c in columns] + [INGESTED_AT.name]
    key_names = [c.name for c in columns if c.primary_key]
    cols_sql = ", ".join(schema.ident(n) for n in names)
    set_sql = ", ".join(f"{schema.ident(n)} = EXCLUDED.{schema.ident(n)}" for n in names if n not in key_names)
    pk = ", ".join(schema.ident(n) for n in key_names)
    path = parquet_path(lake_dir, source, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    full_rows = [(*r, now) for r in rows]
    con = duckdb.connect(str(db_path))
    try:
        con.execute(schema.build_ddl(table, [*columns, INGESTED_AT]))
        have = dict(con.execute(
            "SELECT column_name, data_type FROM duckdb_columns() WHERE schema_name = 'main' AND table_name = ?", [table]
        ).fetchall())
        for c in columns:
            if c.name not in have:
                con.execute(f"ALTER TABLE {tbl} ADD COLUMN {schema.ident(c.name)} {c.sql_type}")
            elif schema.kind(have[c.name]) != "text" and schema.kind(c.sql_type) == "text":
                # existing values become their text form
                con.execute(f"ALTER TABLE {tbl} ALTER COLUMN {schema.ident(c.name)} SET DATA TYPE VARCHAR")
            elif schema.kind(have[c.name]) == "int" and schema.kind(c.sql_type) == "float":
                con.execute(f"ALTER TABLE {tbl} ALTER COLUMN {schema.ident(c.name)} SET DATA TYPE DOUBLE")
        con.execute(f"CREATE OR REPLACE TEMP TABLE _stage AS SELECT * FROM {tbl} LIMIT 0")
        # shortcut: row-by-row insert into staging; switch to Arrow/DataFrame past ~1e5 rows.
        con.executemany(
            f"INSERT INTO _stage ({cols_sql}) VALUES ({', '.join('?' * len(names))})", full_rows
        )
        updated = con.execute(
            f"SELECT count(*) FROM _stage WHERE ({pk}) IN (SELECT ({pk}) FROM {tbl})"
        ).fetchone()[0]
        con.execute("BEGIN")
        try:
            con.execute(
                f"INSERT INTO {tbl} ({cols_sql}) SELECT {cols_sql} FROM _stage "
                f"ON CONFLICT ({pk}) DO UPDATE SET {set_sql}"
            )
            con.execute("COPY _stage TO ? (FORMAT PARQUET)", [str(path)])
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            path.unlink(missing_ok=True)
            raise
    finally:
        con.close()
    return Loaded(len(rows) - updated, updated, path)
