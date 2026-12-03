import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import duckdb

from lakepull import schema
from lakepull.schema import Column

logger = logging.getLogger(__name__)


class Loaded(NamedTuple):
    new: int
    updated: int
    parquet: Path | None


def parquet_path(lake_dir: Path, source: str, now: datetime) -> Path:
    """Hive-partitioned by UTC date; timestamp plus random id keeps names unique."""
    part = lake_dir / source / f"year={now:%Y}" / f"month={now:%m}" / f"day={now:%d}"
    return part / f"batch_{now:%Y%m%d_%H%M%S}_{secrets.token_hex(4)}.parquet"


def upsert(
    db_path: Path,
    lake_dir: Path,
    source: str,
    table: str,
    columns: list[Column],
    rows: list[tuple],
) -> Loaded:
    """Upsert rows (already de-duplicated by id) and write the same rows to Parquet.

    Both happen inside one transaction, so a failed Parquet write rolls back the DB.
    """
    now = datetime.now(timezone.utc)
    pk = schema.ident(schema.primary_key(columns))
    tbl = schema.ident(table)
    cols = [schema.ident(n) for n in schema.insert_columns(columns)]
    cols_sql = ", ".join(cols)
    set_sql = ", ".join(
        f"{schema.ident(n)} = EXCLUDED.{schema.ident(n)}" for n in schema.update_columns(columns)
    )
    path = parquet_path(lake_dir, source, now)
    path.parent.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    full_rows = [(*r, now) for r in rows]
    con = duckdb.connect(str(db_path))
    try:
        con.execute(schema.build_ddl(table, columns))
        con.execute(f"CREATE OR REPLACE TEMP TABLE _stage AS SELECT * FROM {tbl} LIMIT 0")
        # shortcut: row-by-row insert into staging; switch to Arrow/DataFrame past ~1e5 rows.
        con.executemany(
            f"INSERT INTO _stage ({cols_sql}) VALUES ({', '.join('?' * len(cols))})", full_rows
        )
        updated = con.execute(
            f"SELECT count(*) FROM _stage WHERE {pk} IN (SELECT {pk} FROM {tbl})"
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
