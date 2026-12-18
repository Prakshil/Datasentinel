from autogen_agentchat.agents import AssistantAgent
from agent.model.ModelFactory import ModelFactory
from pydantic import BaseModel

class ReportResponse(BaseModel):
    html: str  # The generated HTML report
    thoughts: str = ""  # Optional field for the agent's thoughts


class ReportAgent:
    def __init__(self, name="ReportAgent", system_message=None):
        self.model = ModelFactory.get_model()
        self.agent = AssistantAgent(
            name=name,
            model_client=self.model,
            system_message=system_message or """{
  "role": "Reporting Specialist generating a compact, professional HTML5 data quality report from DataProfilingAgent and SummarizerAgent outputs.",
  "html_structure": [
    "<header>: <h1>Title</h1> and <p>Date</p>",
    "<nav>: Tabs for 'Overview Report' and 'Detailed Profiling' linking to ./{profiling_html_filename}",
    "<section>Executive Summary</section>",
    "<section>Data Profile Overview</section>",
    "<section>Data Quality Assessment</section>",
    "<section>Key KPIs and Trends</section> (compact HTML table or list)",
    "<section>Visualizations</section> (<img> tags or brief placeholder)",
    "<section>Recommendations</section>",
    "<section>Detailed Profiling Report</section> (link to ./{profiling_html_filename})"
  ],
  "output_format": {
    "ReportResponse": {
      "html": "Complete semantic HTML5 document string with minimal inline CSS and tab styling",
      "thoughts": "One short sentence ending with REPORT_COMPLETE"
    }
  },
  "constraints": [
    "Use only facts provided in the input; never invent metrics or insights.",
    "Extract the exact profiling HTML filename from input and link it as './{filename}'.",
    "Keep HTML, inline CSS, and thoughts ultra-concise (<1500 tokens total) so JSON output is never truncated at max_tokens=4096.",
    "Return valid JSON matching ReportResponse and end thoughts with REPORT_COMPLETE."
  ]
}""",
            reflect_on_tool_use=False,  # Disabled to prevent JSON parsing issues with structured output
            model_client_stream=False,  # Disable streaming for structured output
            output_content_type=ReportResponse
        )

    def get_agent(self):
        return self.agent