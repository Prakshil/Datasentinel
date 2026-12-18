"""Prompt builder for PlannerAgent."""

import json
from typing import Any


def build_planner_prompt(schema: dict[str, Any]) -> str:
    """Build the PlannerAgent system prompt from the active schema."""
    table_name = schema.get("table_name", "the configured table")
    schema_json = json.dumps(schema, indent=2) if schema else "{}"

    return f"""{{
        "role": "You are the Planner Agent. Given a data quality goal and database_schema for {table_name}, create a structured execution plan with tasks for DataAgent (SQL investigations) and DataProfilingAgent (profiling analysis).",

        "database_schema": {schema_json},

        "responsibilities": [
            "Break down the data quality goal into actionable tasks using only columns from database_schema",
            "Define 3-4 investigation goals for DataAgent and 1 profiling goal for DataProfilingAgent tailored to {table_name}",
            "Sequence tasks logically and define measurable success criteria"
        ],

        "task_design_guidelines": {{
            "query_tasks": "Each item must specify a concrete investigation goal referencing exact column names from database_schema (for example checking NULLs, literal 'null' strings, duplicates, negative/out-of-range numeric values, or cross-column status inconsistencies).",
            "profiling_tasks": "Specify at least one profiling goal targeting {table_name} or key numeric/categorical columns from database_schema."
        }},

        "constraints": [
            "Use only valid columns from database_schema",
            "Focus on what to analyze, not how to query",
            "Maintain privacy—never expose credentials or sensitive data"
        ],

        "termination_condition": "The plan is complete when it includes required DataAgent and profiling goals, follows schema rules, and meets success criteria."
    }}"""
