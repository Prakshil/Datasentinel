"""Versioned prompt templates for Datasentinel agents."""

from agent.prompts.data_agent import build_data_agent_prompt
from agent.prompts.planner import build_planner_prompt
from agent.prompts.profiling import build_profiling_prompt
from agent.prompts.report import build_report_prompt
from agent.prompts.summarizer import build_summarizer_prompt

PROMPT_VERSION = "2.1.0"

__all__ = [
    "PROMPT_VERSION",
    "build_data_agent_prompt",
    "build_planner_prompt",
    "build_profiling_prompt",
    "build_report_prompt",
    "build_summarizer_prompt",
]
