"""Ready-made questions about one table (the Query tab's buttons). Each returns (SQL, a plain sentence saying what was asked).
Text only: engine.run_query runs the SQL (SELECT only)."""

from lakepull.schema import HASH_COLUMN, ident


def _like(text: str) -> str:
    """An SQL string for a "contains" test: quotes doubled, % and _ taken literally (the query says ESCAPE '\\')."""
    return "'%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("'", "''") + "%'"


def how_many(table: str) -> tuple[str, str]:
    return f"SELECT count(*) AS rows FROM {ident(table)}", f"how many rows are in {table}."


def newest(table: str, columns: list[str]) -> tuple[str, str]:
    hide = f" EXCLUDE ({ident(HASH_COLUMN)})" if HASH_COLUMN in columns else ""
    return f"SELECT *{hide} FROM {ident(table)} ORDER BY ingested_at DESC LIMIT 20", f"the 20 newest rows of {table}."


def count_by(table: str, column: str) -> tuple[str, str]:
    return (
        f"SELECT {ident(column)}, count(*) AS rows FROM {ident(table)} GROUP BY {ident(column)} ORDER BY rows DESC",
        f"how many rows {table} has for each {column}, the most common first.",
    )


def average_by(table: str, number: str, by: str | None = None) -> tuple[str, str]:
    """The average, lowest and highest of a number column, for each value of `by`, or over all rows when `by` is None."""
    n = ident(number)
    stats = f"avg({n}) AS average, min({n}) AS lowest, max({n}) AS highest"
    if by is None:
        return f"SELECT {stats} FROM {ident(table)}", f"the average, lowest and highest {number} over all rows."
    return (
        f"SELECT {ident(by)}, {stats} FROM {ident(table)} GROUP BY {ident(by)} ORDER BY {ident(by)}",
        f"the average, lowest and highest {number} for each {by}.",
    )


def find(table: str, column: str, text: str, columns: list[str]) -> tuple[str, str]:
    hide = f" EXCLUDE ({ident(HASH_COLUMN)})" if HASH_COLUMN in columns else ""
    return (
        f"SELECT *{hide} FROM {ident(table)} WHERE CAST({ident(column)} AS VARCHAR) ILIKE {_like(text)} ESCAPE '\\'",
        f"the rows of {table} where {column} contains \"{text}\".",
    )
