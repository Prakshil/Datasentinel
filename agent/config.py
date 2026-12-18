"""Centralized, typed configuration for Datasentinel."""

import os
from typing import Any, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

SUPPORTED_BACKENDS = {"duckdb", "postgres", "snowflake"}
DEFAULT_REPORT_READER_MAX_BYTES = 10 * 1024 * 1024


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _env_optional_int(name: str) -> Optional[int]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return int(raw.strip())


def _env_optional_str(name: str) -> Optional[str]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return raw.strip()


class Settings(BaseModel):
    """Application settings loaded from environment variables or explicit overrides."""

    # SQL backend configuration
    db_backend: str = "duckdb"
    duckdb_path: str = "./data/datasentinel.duckdb"
    duckdb_bootstrap_sample: bool = True
    postgres_dsn: Optional[str] = None
    postgres_schema: str = "public"
    postgres_bootstrap_sample: bool = True

    # Workflow & safety limits
    reports_dir: str = "ge_reports"
    max_rounds: int = Field(default=7, gt=0)
    profiling_max_rows: int = Field(default=100_000, gt=0)
    query_max_result_rows: int = Field(default=50, gt=0)
    report_reader_max_bytes: int = Field(default=DEFAULT_REPORT_READER_MAX_BYTES, gt=0)

    # Schema discovery
    schema_introspection: bool = True
    target_table: Optional[str] = None
    schema_path: Optional[str] = None
    multi_table_enabled: bool = False
    max_tables: int = Field(default=10, ge=1, le=50)

    # Quality history
    history_enabled: bool = True
    history_db_path: str = "./data/datasentinel_history.duckdb"

    # LLM configuration
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None
    openai_model: str = "gpt-4o-mini"
    openai_max_tokens: Optional[int] = Field(default=None, gt=0)
    model_supports_vision: bool = False
    model_supports_function_calling: bool = True
    model_supports_json_output: bool = True
    model_supports_structured_output: bool = True
    model_context_window: int = Field(default=128_000, gt=0)
    model_family: str = "unknown"

    # Logging & Resilience
    log_level: str = "ERROR"
    log_format: str = "text"
    llm_call_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0)
    artifact_retention_count: int = Field(default=0, ge=0)

    # Alerting
    alert_webhook_url: Optional[str] = None
    alert_smtp_host: Optional[str] = None
    alert_smtp_port: int = Field(default=587, ge=1, le=65535)
    alert_smtp_user: Optional[str] = None
    alert_smtp_password: Optional[str] = None
    alert_email_from: Optional[str] = None
    alert_email_to: Optional[str] = None
    alert_score_drop_threshold: float = Field(default=10.0, ge=0.0)

    # Remediation guardrails (disabled by default)
    allow_remediation_execution: bool = False

    @field_validator("db_backend")
    @classmethod
    def _normalize_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized == "postgresql":
            normalized = "postgres"
        if normalized not in SUPPORTED_BACKENDS:
            raise ValueError(
                f"Unsupported DB_BACKEND={normalized!r}. "
                f"Expected one of: {', '.join(sorted(SUPPORTED_BACKENDS))}"
            )
        return normalized

    @classmethod
    def from_env(cls, load_env: bool = True, **overrides: Any) -> "Settings":
        """Build a Settings instance from environment variables plus explicit overrides."""
        if load_env:
            load_dotenv()

        env_values: dict[str, Any] = {
            "db_backend": os.environ.get("DB_BACKEND", "duckdb"),
            "duckdb_path": _env_optional_str("DUCKDB_PATH") or "./data/datasentinel.duckdb",
            "duckdb_bootstrap_sample": _env_bool("DUCKDB_BOOTSTRAP_SAMPLE", True),
            "postgres_dsn": _env_optional_str("POSTGRES_DSN") or _env_optional_str("DATABASE_URL"),
            "postgres_schema": _env_optional_str("POSTGRES_SCHEMA") or "public",
            "postgres_bootstrap_sample": _env_bool("POSTGRES_BOOTSTRAP_SAMPLE", True),
            "reports_dir": _env_optional_str("REPORTS_DIR") or "ge_reports",
            "max_rounds": _env_int("MAX_ROUNDS", 7),
            "profiling_max_rows": _env_int("PROFILING_MAX_ROWS", 100_000),
            "query_max_result_rows": _env_int("QUERY_MAX_RESULT_ROWS", 50),
            "report_reader_max_bytes": _env_int(
                "REPORT_READER_MAX_BYTES", DEFAULT_REPORT_READER_MAX_BYTES
            ),
            "schema_introspection": _env_bool("SCHEMA_INTROSPECTION", True),
            "target_table": _env_optional_str("TARGET_TABLE"),
            "schema_path": _env_optional_str("SCHEMA_PATH"),
            "multi_table_enabled": _env_bool("MULTI_TABLE_ENABLED", False),
            "max_tables": _env_int("MAX_TABLES", 10),
            "history_enabled": _env_bool("HISTORY_ENABLED", True),
            "history_db_path": (
                _env_optional_str("HISTORY_DB_PATH") or "./data/datasentinel_history.duckdb"
            ),
            "openai_api_key": _env_optional_str("OPENAI_API_KEY"),
            "openai_base_url": (
                _env_optional_str("OPENAI_BASE_URL")
                or _env_optional_str("OPENROUTER_BASE_URL")
                or _env_optional_str("OLLAMA_BASE_URL")
            ),
            "openai_model": (
                _env_optional_str("OPENAI_MODEL")
                or _env_optional_str("OPENROUTER_MODEL")
                or _env_optional_str("OLLAMA_MODEL")
                or "gpt-4o-mini"
            ),
            "openai_max_tokens": (
                _env_optional_int("OPENAI_MAX_TOKENS")
                or _env_optional_int("MODEL_MAX_TOKENS")
            ),
            "model_supports_vision": _env_bool("MODEL_SUPPORTS_VISION", False),
            "model_supports_function_calling": _env_bool("MODEL_SUPPORTS_FUNCTION_CALLING", True),
            "model_supports_json_output": _env_bool("MODEL_SUPPORTS_JSON_OUTPUT", True),
            "model_supports_structured_output": _env_bool("MODEL_SUPPORTS_STRUCTURED_OUTPUT", True),
            "model_context_window": _env_int("MODEL_CONTEXT_WINDOW", 128_000),
            "model_family": _env_optional_str("MODEL_FAMILY") or "unknown",
            "log_level": (_env_optional_str("LOG_LEVEL") or "ERROR").upper(),
            "log_format": (_env_optional_str("LOG_FORMAT") or "text").lower(),
            "llm_call_timeout_seconds": float(
                os.environ.get("LLM_CALL_TIMEOUT_SECONDS", "120.0")
            ),
            "llm_max_retries": _env_int("LLM_MAX_RETRIES", 2),
            "artifact_retention_count": _env_int("ARTIFACT_RETENTION_COUNT", 0),
            "alert_webhook_url": _env_optional_str("ALERT_WEBHOOK_URL"),
            "alert_smtp_host": _env_optional_str("ALERT_SMTP_HOST"),
            "alert_smtp_port": _env_int("ALERT_SMTP_PORT", 587),
            "alert_smtp_user": _env_optional_str("ALERT_SMTP_USER"),
            "alert_smtp_password": _env_optional_str("ALERT_SMTP_PASSWORD"),
            "alert_email_from": _env_optional_str("ALERT_EMAIL_FROM"),
            "alert_email_to": _env_optional_str("ALERT_EMAIL_TO"),
            "alert_score_drop_threshold": float(
                os.environ.get("ALERT_SCORE_DROP_THRESHOLD", "10.0")
            ),
            "allow_remediation_execution": _env_bool("ALLOW_REMEDIATION_EXECUTION", False),
        }

        for key, val in overrides.items():
            if val is not None:
                env_values[key] = val

        return cls(**env_values)
