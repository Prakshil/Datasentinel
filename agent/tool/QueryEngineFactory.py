"""Select the SQL backend used by the AutoGen query and profiling tools.

Set ``DB_BACKEND`` in the environment (or ``.env``):

- ``duckdb`` (default): local file, no account or payment details required
- ``postgres`` / ``postgresql``: local or hosted PostgreSQL via psycopg 3
- ``snowflake``: existing SnowflakeQueryEngine, requires Snowflake credentials

The factory is intentionally import-light: backend modules are imported only
when selected, so choosing DuckDB never requires Snowflake credentials.
"""

import os
from typing import Any

from dotenv import load_dotenv

SUPPORTED_BACKENDS = {"duckdb", "postgres", "snowflake"}
BACKEND_LABELS = {"duckdb": "DuckDB", "postgres": "PostgreSQL", "snowflake": "Snowflake"}

# Dialect-specific rules injected into the DataAgent prompt. PostgreSQL has no
# TRY_CAST, so it gets a regex-guarded CAST pattern instead.
DIALECT_RULES = {
    "duckdb": [
        "TRY_CAST is available; use it for text columns that may contain 'null'.",
        "Quote mixed-case column names with double quotes.",
        "Never use DuckDB reserved SQL keywords (such as column, table, unpivot, pivot, date, order, group, select) as unquoted CTE names or column aliases; use safe aliases like col_name or unpivoted.",
        "Use LIMIT to sample results.",
    ],
    "snowflake": [
        "TRY_CAST is available; use it for text columns that may contain 'null'.",
        "Quote mixed-case column names with double quotes.",
        "Use LIMIT to sample results.",
    ],
    "postgres": [
        "Do NOT use TRY_CAST; PostgreSQL does not support it.",
        "For text columns holding numbers or 'null', use "
        "CAST(NULLIF(column, 'null') AS DECIMAL(10,2)) or a regex-guarded CASE expression.",
        "Quote identifiers exactly as listed in the schema (for example, "
        "\"DATE\" and \"Booking Status\"); unquoted identifiers become lowercase.",
        "Use LIMIT to sample results.",
    ],
}


def get_backend_name() -> str:
    """Return the normalized configured backend name."""
    load_dotenv()
    backend = os.getenv("DB_BACKEND", "duckdb").strip().lower()
    if backend == "postgresql":
        backend = "postgres"
    if backend not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unsupported DB_BACKEND={backend!r}. "
            f"Expected one of: {', '.join(sorted(SUPPORTED_BACKENDS))}"
        )
    return backend


def _normalize_backend(raw_backend: str | None) -> str:
    if raw_backend is None:
        return get_backend_name()
    backend = raw_backend.strip().lower()
    if backend == "postgresql":
        backend = "postgres"
    if backend not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unsupported database backend {backend!r}. "
            f"Expected one of: {', '.join(sorted(SUPPORTED_BACKENDS))}"
        )
    return backend


def get_backend_label(backend: str | None = None) -> str:
    """Return a human-readable backend name for prompts and logs."""
    return BACKEND_LABELS[_normalize_backend(backend)]


def get_sql_dialect_rules(backend: str | None = None) -> list[str]:
    """Return SQL rules for the configured backend."""
    return list(DIALECT_RULES[_normalize_backend(backend)])


def get_query_engine(backend: str | None = None, settings: Any = None) -> Any:
    """Create the query engine for the selected backend and optional Settings."""
    selected = backend or (getattr(settings, "db_backend", None) if settings is not None else None)
    backend_name = _normalize_backend(selected)

    if backend_name == "duckdb":
        from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine

        if settings is not None and getattr(settings, "duckdb_path", None):
            return DuckDBQueryEngine(db_path=settings.duckdb_path)
        return DuckDBQueryEngine()

    if backend_name == "postgres":
        from agent.tool.PostgresQueryEngine import PostgresQueryEngine

        if settings is not None:
            return PostgresQueryEngine(
                dsn=getattr(settings, "postgres_dsn", None),
                schema=getattr(settings, "postgres_schema", None),
            )
        return PostgresQueryEngine()

    from agent.tool.SnowflakeQueryEngine import SnowflakeQueryEngine

    return SnowflakeQueryEngine()
