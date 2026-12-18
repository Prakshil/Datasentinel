from typing import Any, Optional

from autogen_agentchat.agents import AssistantAgent
from pydantic import BaseModel

from agent.model.ModelFactory import ModelFactory
from agent.prompts import build_summarizer_prompt
from agent.schema import load_static_schema
from agent.tool.ProfilingReportReaderToolFactory import ProfilingReportReaderToolFactory


class DataQualityIssue(BaseModel):
    type: str  # e.g., "Missing Values", "Type Mismatch"
    severity: str  # One of "Critical", "High", "Medium", "Low"
    evidence_query: str  # The SQL query used to gather evidence
    evidence_description: str  # Description of the evidence found


class DataQualityAgentReport(BaseModel):
    summary: str  # One-paragraph high-level assessment
    issues: list[DataQualityIssue]  # List of data quality issues
    recommendations: list[str]  # Ordered remediation steps with estimated priority and impact
    required_followup_queries: list[str]  # List of SQL queries to run for deeper investigation (if any)
    analysis_complete: bool  # Flag to indicate if analysis is complete


class SummarizerAgent:
    def __init__(
        self,
        name: str = "SummarizerAgent",
        system_message: Optional[str] = None,
        reports_dir: str = "ge_reports",
        model_client: Optional[Any] = None,
        schema: Optional[dict[str, Any]] = None,
    ):
        self.model = model_client if model_client is not None else ModelFactory.get_model()
        self.profile_reader_factory = ProfilingReportReaderToolFactory(reports_dir=reports_dir)
        self.schema = schema if schema is not None else self._get_schema()
        self.tools = [self.profile_reader_factory.create_read_tool()]
        self.agent = AssistantAgent(
            name=name,
            model_client=self.model,
            description="Summarizer Agent for Data Quality Issue Reporting",
            tools=self.tools,
            system_message=system_message or self._system_message(),
            # Read the profiling report tool result, then emit DataQualityAgentReport.
            reflect_on_tool_use=True,
            max_tool_iterations=3,
            model_client_stream=False,  # Disable streaming for structured output
            output_content_type=DataQualityAgentReport,
        )

    def _system_message(self) -> str:
        """Return the default system prompt grounded in the loaded schema."""
        return build_summarizer_prompt(self.schema)

    def _get_schema(self):
        """Load table schema from metadata/schema.json"""
        return load_static_schema()

    def get_agent(self):
        return self.agent
