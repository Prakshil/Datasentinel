from typing import Any, List, Optional

from autogen_agentchat.agents import AssistantAgent
from pydantic import BaseModel

from agent.model.ModelFactory import ModelFactory
from agent.prompts import build_profiling_prompt
from agent.schema import load_static_schema
from agent.tool.QueryEngineFactory import get_backend_label
from agent.tool.SnowflakeDataProfilingToolFactory import SnowflakeDataProfilingToolFactory


class DataProfilingTasksExecuted(BaseModel):
    """Result of a single data profiling operation"""
    task_purpose: str  # Why this profiling was performed
    query_or_dataset: str  # The SQL query or dataset profiled
    row_count: int  # Number of rows profiled
    column_count: int  # Number of columns profiled
    html_report_path: str  # Path to generated HTML report
    json_report_path: str  # Path to generated JSON report


class DataProfilingReport(BaseModel):
    """Complete report from DataProfilingAgent after executing profiling tasks"""
    plan_goal: str  # The original profiling goal
    tasks_executed: List[DataProfilingTasksExecuted]  # All profiling operations performed
    next_steps: List[str]  # Recommended follow-up actions


class DataProfilingAgent:
    """
    A specialized agent for data profiling and quality assessment using ydata-profiling.
    """

    def __init__(
        self,
        name: str = "DataProfilingAgent",
        system_message: Optional[str] = None,
        reports_dir: str = "ge_reports",
        model_client: Optional[Any] = None,
        query_engine: Optional[Any] = None,
        schema: Optional[dict[str, Any]] = None,
        max_rows: Optional[int] = None,
    ):
        """
        Initialize the DataProfilingAgent.

        Args:
            name: Name of the agent
            system_message: Custom system prompt for the agent
            reports_dir: Directory for storing generated reports
            model_client: Optional pre-built model client for reuse
            query_engine: Optional pre-built SQL query engine for reuse
            schema: Optional pre-loaded/introspected schema dictionary
            max_rows: Optional row cap for profiling
        """
        factory_kwargs: dict[str, Any] = {"reports_dir": reports_dir}
        if max_rows is not None:
            factory_kwargs["max_rows"] = max_rows
        if query_engine is not None:
            factory_kwargs["query_engine"] = query_engine

        self.profiling_tool_factory = SnowflakeDataProfilingToolFactory(**factory_kwargs)
        self.max_rows = max_rows or 100_000
        self.model = model_client if model_client is not None else ModelFactory.get_model()
        self.tools = [
            self.profiling_tool_factory.create_profile_tool()
        ]
        self.schema = schema if schema is not None else self._get_schema()
        self.agent = AssistantAgent(
            name=name,
            tools=self.tools,
            model_client=self.model,
            description="Data Profiling Agent for analyzing data quality and generating reports",
            system_message=system_message or self._system_message(),
            model_client_stream=False,  # Disable streaming for structured output
            # Reflect on tool results so the final reply is a DataProfilingReport,
            # not a ToolCallSummaryMessage.
            reflect_on_tool_use=True,
            max_tool_iterations=3,
            output_content_type=DataProfilingReport,
        )

    def _system_message(self) -> str:
        """Return the default agent description/system prompt."""
        return build_profiling_prompt(self.schema, get_backend_label(), max_rows=self.max_rows)

    def _get_schema(self):
        """Load table schema from metadata/schema.json"""
        return load_static_schema()

    def get_agent(self):
        """Get the configured AutoGen agent."""
        return self.agent
