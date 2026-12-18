from agent.tool.QueryEngineFactory import get_query_engine, get_backend_label
from autogen_core.tools import FunctionTool

class SnowflakeQueryToolFactory:
    """
    Factory class to create AutoGen FunctionTools for the configured SQL backend.

    The class name is kept for compatibility with existing callers and tests.
    Set ``DB_BACKEND=duckdb`` (default) to run locally without Snowflake.
    """
    def __init__(self):
        self.snowflake_instance = get_query_engine()

    def create_query_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's execute_query method.

        Returns:
            FunctionTool: AutoGen tool for executing SQL queries
        """
        try:
            return FunctionTool(
                self.snowflake_instance.execute_query,
                description=f"Execute SQL queries on the configured {get_backend_label()} database. Returns structured data with success status, results, and metadata.",
                strict=True
            )
        except ImportError:
            raise ImportError("autogen-core is required. Install with: pip install autogen-core")

    def create_table_info_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's get_table_info method.

        Returns:
            FunctionTool: AutoGen tool for getting table information
        """
        try:
            return FunctionTool(
                self.snowflake_instance.get_table_info,
                description=f"Get detailed information about a {get_backend_label()} table including column names, data types, and metadata.",
                strict=True
            )
        except ImportError:
            raise ImportError("autogen-core is required. Install with: pip install autogen-core")

    def create_list_tables_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the configured engine's list_tables method.

        Returns:
            FunctionTool: AutoGen tool for listing tables
        """
        try:
            return FunctionTool(
                self.snowflake_instance.list_tables,
                description=f"List all tables in the configured {get_backend_label()} schema/database with metadata including table types.",
                strict=True
            )
        except ImportError:
            raise ImportError("autogen-core is required. Install with: pip install autogen-core")