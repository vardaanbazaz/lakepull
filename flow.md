# Flow

## Entry points

- Console script `lakepull` -> `lakepull/cli.py:main` (also `python -m lakepull.cli`).
- No server, routes or background jobs.

## Order of execution

1. `cli.py:main` sets up stderr logging, parses args (`cli.py:build_parser`), calls the subcommand.
2. `LakepullError` is caught in `main`: prints `error: ...`, returns 1. Other exceptions are not caught.

| Command | Handler | Does |
| --- | --- | --- |
| `init` | `cli.py:cmd_init` | `config.py:init` writes config (if absent) and creates the data folder |
| `sources` | `cli.py:cmd_sources` | prints `sources/__init__.py:REGISTRY` keys |
| `run <source> [--pages N]` | `cli.py:cmd_run` | `config.py:load_config` -> `pipeline.py:run` |
| `query "<SQL>"` | `cli.py:cmd_query` | `config.py:load_config` -> read-only DuckDB connect -> `rel.show()` |

## Call graph for `run`

```mermaid
flowchart TD
    main[cli.py:main] --> cmd_run[cli.py:cmd_run]
    cmd_run --> load_config[config.py:load_config]
    cmd_run --> run[pipeline.py:run]
    run --> get[sources/__init__.py:get]
    run --> make_session[http.py:make_session]
    run --> fetch[sources/breweries.py:fetch]
    fetch --> get_json[http.py:get_json]
    run --> transform[transform.py:transform]
    transform --> coerce[schema.py:coerce]
    run --> upsert[load.py:upsert]
    upsert --> build_ddl[schema.py:build_ddl]
    upsert --> ident[schema.py:ident]
    upsert --> parquet_path[load.py:parquet_path]
```

Inside `load.py:upsert`: create table if missing -> temp `_stage` table -> insert rows -> count ids already present (updated) -> BEGIN -> `INSERT ... ON CONFLICT DO UPDATE` -> `COPY _stage TO` Parquet -> COMMIT (ROLLBACK and delete the file on error).

## Files

- `schema.py`: `Column`, identifier quoting, DDL/INSERT/UPDATE column lists, value coercion.
- `sources/<name>.py`: `NAME`, `TABLE`, `COLUMNS`, `fetch`.
- `errors.py`: `LakepullError`.
