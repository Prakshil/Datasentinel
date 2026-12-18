from pydantic import BaseModel
from autogen_agentchat.agents import AssistantAgent
from agent.model.ModelFactory import ModelFactory
import json
import os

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
    def __init__(self, name="SummarizerAgent", system_message=None, reports_dir: str = "ge_reports"):
        self.model = ModelFactory.get_model()
        self.profile_reader_factory = ProfilingReportReaderToolFactory(reports_dir=reports_dir)
        self.schema = self._get_schema()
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
            output_content_type=DataQualityAgentReport
        )

    def _system_message(self) -> str:
        """Return the default system prompt grounded in the loaded schema."""
        table_name = self.schema.get("table_name", "TARGET_TABLE")
        return json.dumps({
            "role": "You are the SummarizerAgent. Combine outputs from DataAgent and ProfilingAgent to produce a unified data quality summary highlighting key issues, evidence, and recommendations.",

            "schema": self.schema,

            "capabilities": {
                "data_sources": ["DataAgent", "ProfilingAgent"],
                "actions": [
                    "Correlate data samples with profiling statistics",
                    "Identify discrepancies, anomalies, and type mismatches",
                    "Summarize key findings with evidence and remediation steps"
                ]
            },

            "output_format": {
                "summary": "One-paragraph overview of combined findings",
                "issues": [
                    {
                        "type": "Missing Values",
                        "severity": "High",
                        "evidence_query": f"SELECT COUNT(*) FROM \"{table_name}\" WHERE <column> IS NULL",
                        "evidence_description": "Quantified description of records affected"
                    }
                ],
                "recommendations": [
                    "Prioritized remediation step grounded in the schema and findings"
                ],
                "required_followup_queries": [
                    f"SELECT <columns> FROM \"{table_name}\" WHERE <condition> LIMIT 20"
                ],
                "analysis_complete": True
            },

            "constraints": [
                "Correlate DataAgent and ProfilingAgent findings consistently",
                "Use profiling metrics to validate data observations",
                "Never expose credentials, secrets, or PII",
                "Output must match DataQualityAgentReport schema in valid JSON"
            ],

            "termination_condition": "Summarize findings once, produce a complete DataQualityAgentReport, and terminate execution."
        })

    def _get_schema(self):
        """Load table schema from metadata/schema.json"""
        schema_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'metadata', 'schema.json')
        try:
            with open(schema_path, 'r') as f:
                return json.load(f)
        except FileNotFoundError:
            print(f"Warning: Schema file not found at {schema_path}")
            return {}
        except json.JSONDecodeError:
            print(f"Warning: Invalid JSON in schema file {schema_path}")
            return {}
        
    def get_agent(self):
        return self.agent