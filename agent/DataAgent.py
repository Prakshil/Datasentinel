from typing import Any, Optional

from autogen_agentchat.agents import AssistantAgent
from pydantic import BaseModel

from agent.model.ModelFactory import ModelFactory
from agent.prompts import build_data_agent_prompt
from agent.schema import load_static_schema
from agent.tool.QueryEngineFactory import get_backend_label, get_sql_dialect_rules
from agent.tool.SnowflakeQueryToolFactory import SnowflakeQueryToolFactory


class QueryExecution(BaseModel):
    """Result of a single query execution"""
    investigation_goal: str  # What was being investigated
    sql_query: str  # The actual SQL query executed
    row_count: int  # Number of rows returned
    sample_data: str  # Sample of the data (first 10 rows as string)
    summary: str  # Brief summary of findings


class DataAgentReport(BaseModel):
    """Complete report from DataAgent after executing plan tasks"""
    plan_goal: str  # The original goal from the plan
    tasks_executed: list[QueryExecution]  # All query executions
    next_steps: list[str]  # Recommended follow-up actions


class DataAgent:
    def __init__(
        self,
        name: str = "DataAgent",
        system_message: Optional[str] = None,
        model_client: Optional[Any] = None,
        query_engine: Optional[Any] = None,
        schema: Optional[dict[str, Any]] = None,
        max_result_rows: Optional[int] = None,
        backend: Optional[str] = None,
    ):
        """
        Initialize DataAgent.

        Args:
            name: Agent name
            system_message: Custom system prompt
            model_client: Optional pre-built model client for reuse
            query_engine: Optional pre-built SQL query engine for reuse
            schema: Optional pre-loaded/introspected schema dictionary
            max_result_rows: Optional cap on LLM-visible rows returned per query
            backend: Optional backend override for dialect prompt rules
        """
        self.backend = backend
        factory_kwargs: dict[str, Any] = {}
        if max_result_rows is not None:
            factory_kwargs["max_result_rows"] = max_result_rows
        if query_engine is not None:
            factory_kwargs["query_engine"] = query_engine

        self.snowflakeToolFactory = SnowflakeQueryToolFactory(**factory_kwargs)
        self.model = model_client if model_client is not None else ModelFactory.get_model()
        self.schema = schema if schema is not None else self._get_schema()
        self.tools = [
            self.snowflakeToolFactory.create_query_tool(),
            self.snowflakeToolFactory.create_table_info_tool(),
            self.snowflakeToolFactory.create_list_tables_tool(),
        ]

        self.agent = AssistantAgent(
            name=name,
            tools=self.tools,
            model_client=self.model,
            description="Data Investigation Agent for identifying data quality issues",
            system_message=system_message or self._system_message(),
            model_client_stream=False,  # Disable streaming for structured output
            # Structured output requires a final model reply after tool calls; otherwise
            # the agent stops at a ToolCallSummaryMessage and no DataAgentReport is produced.
            reflect_on_tool_use=True,
            max_tool_iterations=5,
            output_content_type=DataAgentReport,
        )

    def _system_message(self) -> str:
        backend_name = getattr(self, "backend", None)
        return build_data_agent_prompt(
            self.schema,
            get_backend_label(backend_name),
            get_sql_dialect_rules(backend_name),
        )

    def _get_schema(self):
        """Load table schema from metadata/schema.json"""
        return load_static_schema()

    def get_agent(self):
        return self.agent
