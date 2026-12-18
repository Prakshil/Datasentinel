import datetime
import decimal
from typing import Any, Dict, Optional

import pandas as pd
from autogen_core.tools import FunctionTool

from agent.tool.QueryEngineFactory import get_backend_label, get_query_engine


def _json_safe_value(value: Any) -> Any:
    """Recursively convert database/pandas values into strict JSON primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): _json_safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    if hasattr(value, "item"):  # numpy scalars
        return _json_safe_value(value.item())
    return str(value)


class SnowflakeQueryToolFactory:
    """
    Factory class to create AutoGen FunctionTools for the configured SQL backend.

    The class name is kept for compatibility with existing callers and tests.
    Set ``DB_BACKEND=duckdb`` (default) to run locally without Snowflake.
    """

    DEFAULT_MAX_RESULT_ROWS = 50

    def __init__(
        self,
        max_result_rows: int = DEFAULT_MAX_RESULT_ROWS,
        query_engine: Optional[Any] = None,
    ):
        if max_result_rows <= 0:
            raise ValueError("max_result_rows must be positive")
        self.snowflake_instance = query_engine if query_engine is not None else get_query_engine()
        self.max_result_rows = max_result_rows

    def _execute_query_for_agent(
        self,
        query: str,
        goal: str,
        return_format: str,
    ) -> Dict[str, Any]:
        """Execute a query via the configured engine and return a JSON-safe, bounded payload."""
        raw = self.snowflake_instance.execute_query(query, goal, return_format)
        sanitized = {k: v for k, v in raw.items() if k != "data_frame"}

        data = sanitized.get("data")
        records: Any
        if isinstance(data, pd.DataFrame):
            records = data.to_dict("records") if not data.empty else []
        elif isinstance(data, (list, tuple)):
            records = list(data)
        else:
            records = data

        if isinstance(records, list):
            truncated = len(records) > self.max_result_rows
            if truncated:
                records = records[: self.max_result_rows]
            sanitized["data"] = _json_safe_value(records)
            sanitized["truncated"] = truncated
            sanitized["returned_rows"] = len(records)
        else:
            sanitized["data"] = _json_safe_value(records)

        return _json_safe_value(sanitized)

    def create_query_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's execute_query method.

        Returns:
            FunctionTool: AutoGen tool for executing SQL queries
        """
        try:
            # Expose a named wrapper so the AutoGen tool name remains "execute_query".
            def execute_query(query: str, goal: str, return_format: str) -> Dict[str, Any]:
                """Execute a SQL query and return JSON-safe, row-bounded results."""
                return self._execute_query_for_agent(query, goal, return_format)

            return FunctionTool(
                execute_query,
                description=f"Execute SQL queries on the configured {get_backend_label()} database. Returns structured data with success status, results, and metadata.",
                strict=True,
            )
        except ImportError as exc:
            raise ImportError(
                "autogen-core is required. Install with: pip install autogen-core"
            ) from exc

    def create_table_info_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's get_table_info method.

        Returns:
            FunctionTool: AutoGen tool for getting table information
        """
        try:
            def get_table_info(table_name: str, schema_name: str, database: str) -> Dict[str, Any]:
                """Return column names, types, and metadata for the target table."""
                return self.snowflake_instance.get_table_info(table_name, schema_name, database)

            return FunctionTool(
                get_table_info,
                description=f"Get detailed information about a {get_backend_label()} table including column names, data types, and metadata.",
                strict=True,
            )
        except ImportError as exc:
            raise ImportError(
                "autogen-core is required. Install with: pip install autogen-core"
            ) from exc

    def create_list_tables_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's list_tables method.

        Returns:
            FunctionTool: AutoGen tool for listing tables
        """
        try:
            def list_tables(schema_name: str, database: str) -> Dict[str, Any]:
                """List base tables in the configured schema/database."""
                return self.snowflake_instance.list_tables(schema_name, database)

            return FunctionTool(
                list_tables,
                description=f"List all tables in the configured {get_backend_label()} schema/database with metadata including table types.",
                strict=True,
            )
        except ImportError as exc:
            raise ImportError(
                "autogen-core is required. Install with: pip install autogen-core"
            ) from exc
