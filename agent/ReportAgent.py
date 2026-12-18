from typing import Any, Optional

from autogen_agentchat.agents import AssistantAgent
from pydantic import BaseModel

from agent.model.ModelFactory import ModelFactory
from agent.prompts import build_report_prompt


class ReportResponse(BaseModel):
    html: str  # The generated HTML report
    thoughts: str = ""  # Optional field for the agent's thoughts


class ReportAgent:
    def __init__(
        self,
        name: str = "ReportAgent",
        system_message: Optional[str] = None,
        model_client: Optional[Any] = None,
    ):
        self.model = model_client if model_client is not None else ModelFactory.get_model()
        self.agent = AssistantAgent(
            name=name,
            model_client=self.model,
            system_message=system_message or build_report_prompt(),
            reflect_on_tool_use=False,  # Disabled to prevent JSON parsing issues with structured output
            model_client_stream=False,  # Disable streaming for structured output
            output_content_type=ReportResponse,
        )

    def get_agent(self):
        return self.agent
