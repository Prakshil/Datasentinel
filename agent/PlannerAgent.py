from typing import Any, Optional

from autogen_agentchat.agents import AssistantAgent
from pydantic import BaseModel

from agent.model.ModelFactory import ModelFactory
from agent.prompts import build_planner_prompt
from agent.schema import load_static_schema


class QueryTask(BaseModel):
    """A specific query task for DataAgent"""
    goal: str  # What DataAgent should investigate (DataAgent will determine the SQL)


class ProfilingTask(BaseModel):
    """A specific profiling task for DataProfilingAgent"""
    goal: str  # What to profile (DataProfilingAgent will determine the SQL or table)


class DataQualityPlan(BaseModel):
    """Complete plan for data quality analysis"""
    goal: str  # The original data quality goal
    query_tasks: list[QueryTask]  # Tasks for DataAgent
    profiling_tasks: list[ProfilingTask]  # Tasks for DataProfilingAgent
    execution_sequence: list[str]  # Order of execution (e.g., ["query_1", "profile_1", "query_2"])
    success_criteria: list[str]  # How to know if the goal is achieved


class PlannerAgent:
    """
    Planner Agent that takes a data quality goal and creates a comprehensive plan
    with specific tasks for DataAgent (queries) and DataProfilingAgent (profiling).
    """

    def __init__(
        self,
        name: str = "PlannerAgent",
        system_message: Optional[str] = None,
        model_client: Optional[Any] = None,
        schema: Optional[dict[str, Any]] = None,
    ):
        """
        Initialize the PlannerAgent.

        Args:
            name: Name of the agent
            system_message: Custom system message/prompt for the agent
            model_client: Optional pre-built model client for reuse
            schema: Optional pre-loaded/introspected schema dictionary
        """
        self.model = model_client if model_client is not None else ModelFactory.get_model()
        self.schema = schema if schema is not None else self._load_schema()

        self.agent = AssistantAgent(
            name=name,
            model_client=self.model,
            description="Planner Agent for Data Quality Analysis",
            system_message=system_message or self._system_message(),
            model_client_stream=False,  # Disable streaming for structured output
            reflect_on_tool_use=False,  # Planner doesn't use tools, it creates plans
            output_content_type=DataQualityPlan,
        )

    def _load_schema(self) -> dict:
        """Load table schema from metadata/schema.json"""
        return load_static_schema()

    def _system_message(self) -> str:
        """Return the default agent description/system prompt."""
        return build_planner_prompt(self.schema)

    def get_agent(self):
        """Return the AutoGen agent instance"""
        return self.agent
