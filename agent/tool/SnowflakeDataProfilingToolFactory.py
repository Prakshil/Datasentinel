from typing import Any, Optional

from autogen_core.tools import FunctionTool

from agent.tool.QueryEngineFactory import get_backend_label
from agent.tool.SnowflakeDataProfilingTool import SnowflakeDataProfilingTool


class SnowflakeDataProfilingToolFactory:
    """
    Factory class to create AutoGen FunctionTools for SnowflakeDataProfilingTool methods.
    """
    def __init__(
        self,
        reports_dir: str = "ge_reports",
        max_rows: Optional[int] = None,
        query_engine: Optional[Any] = None,
    ):
        """
        Initialize the factory with a SnowflakeDataProfilingTool instance.
        
        Args:
            reports_dir (str): Directory path for storing generated reports
            max_rows (Optional[int]): Maximum rows to profile per run
            query_engine (Optional[Any]): Optional shared query engine instance
        """
        kwargs: dict[str, Any] = {"reports_dir": reports_dir}
        if max_rows is not None:
            kwargs["max_rows"] = max_rows
        if query_engine is not None:
            kwargs["query_engine"] = query_engine
        self.profiling_instance = SnowflakeDataProfilingTool(**kwargs)

    def create_profile_tool(self):
        """
        Create an AutoGen FunctionTool wrapping the SnowflakeDataProfilingTool.profile_data method.

        Returns:
            FunctionTool: AutoGen tool for profiling data with ydata-profiling
        """
        try:
            return FunctionTool(
                self.profiling_instance.profile_data,
                description=f"""Profile a dataset from the configured {get_backend_label()} database using ydata-profiling.
                Executes a SQL query, analyzes the data quality, and generates comprehensive
                interactive HTML and JSON reports with statistics, correlations, missing values analysis, 
                and visualizations. Returns metrics including null counts, data types, distributions, 
                correlations, and quality scores.""",
                strict=True
            )
        except ImportError as exc:
            raise ImportError(
                "autogen-core is required. Install with: pip install autogen-core"
            ) from exc