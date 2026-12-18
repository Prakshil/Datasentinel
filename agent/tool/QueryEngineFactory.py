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


def get_backend_label() -> str:
    """Return a human-readable backend name for prompts and logs."""
    return BACKEND_LABELS[get_backend_name()]


def get_sql_dialect_rules() -> list[str]:
    """Return SQL rules for the configured backend."""
    return list(DIALECT_RULES[get_backend_name()])


def get_query_engine(backend: str | None = None) -> Any:
    """Create the query engine for the selected backend."""
    backend_name = (backend or get_backend_name()).strip().lower()
    if backend_name == "postgresql":
        backend_name = "postgres"
    if backend_name not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"Unsupported database backend {backend_name!r}. "
            f"Expected one of: {', '.join(sorted(SUPPORTED_BACKENDS))}"
        )

    if backend_name == "duckdb":
        from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine

        return DuckDBQueryEngine()

    if backend_name == "postgres":
        from agent.tool.PostgresQueryEngine import PostgresQueryEngine

        return PostgresQueryEngine()

    from agent.tool.SnowflakeQueryEngine import SnowflakeQueryEngine

    return SnowflakeQueryEngine()
