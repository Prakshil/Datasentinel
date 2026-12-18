from agent.tool.SnowflakeDataProfilingTool import SnowflakeDataProfilingTool
from agent.tool.QueryEngineFactory import get_backend_label
from autogen_core.tools import FunctionTool

class SnowflakeDataProfilingToolFactory:
    """
    Factory class to create AutoGen FunctionTools for SnowflakeDataProfilingTool methods.
    """
    def __init__(self, reports_dir: str = "ge_reports"):
        """
        Initialize the factory with a SnowflakeDataProfilingTool instance.
        
        Args:
            reports_dir (str): Directory path for storing generated reports
        """
        self.profiling_instance = SnowflakeDataProfilingTool(reports_dir=reports_dir)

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
        except ImportError:
            raise ImportError("autogen-core is required. Install with: pip install autogen-core")