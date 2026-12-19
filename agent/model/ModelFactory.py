import os
from typing import Any, Optional, cast

from autogen_core.models import ModelInfo
from autogen_ext.models.openai import OpenAIChatCompletionClient
from dotenv import load_dotenv

from agent.config import Settings


class ModelFactory:
    """Factory to create model client instances."""

    @staticmethod
    def get_model(
        model: str = "gpt-4o-mini",
        max_tokens: int | None = None,
        settings: Optional[Settings] = None,
    ):
        """
        Create an AutoGen OpenAI-compatible chat client.

        This project primarily uses `OPENAI_API_KEY`, but it can also talk to
        OpenAI-compatible providers (OpenRouter/Ollama) by using env vars:
        - `OPENAI_BASE_URL` (e.g. OpenRouter: https://openrouter.ai/api/v1)
        - `OPENAI_MODEL`    (provider-specific model id)
        """
        if settings is None:
            load_dotenv()
            settings = Settings.from_env(load_env=False)

        resolved_model = (
            settings.openai_model
            if (
                os.environ.get("OPENAI_MODEL")
                or os.environ.get("OPENROUTER_MODEL")
                or os.environ.get("OLLAMA_MODEL")
                or settings.openai_model != "gpt-4o-mini"
            )
            else model
        )

        if not settings.openai_api_key:
            raise EnvironmentError(
                "OPENAI_API_KEY not set. Export it in your environment or add it to a .env file."
            )

        api_key = settings.openai_api_key
        base_url = settings.openai_base_url

        # Known OpenAI model prefixes — these are recognized natively by autogen_ext
        OPENAI_PREFIXES = ("gpt-", "o1", "o3", "text-", "davinci", "babbage", "curie", "ada")
        is_openai_model = any(resolved_model.startswith(p) for p in OPENAI_PREFIXES)

        # For non-OpenAI models (OpenRouter, Ollama, etc.), autogen_ext requires
        # an explicit model_info dict since it cannot look up capabilities automatically.
        model_info: Optional[ModelInfo] = None
        if not is_openai_model:
            model_info = cast(
                ModelInfo,
                {
                    "vision": settings.model_supports_vision,
                    "function_calling": settings.model_supports_function_calling,
                    "json_output": settings.model_supports_json_output,
                    "family": settings.model_family,
                    "structured_output": settings.model_supports_structured_output,
                    "context_window": settings.model_context_window,
                },
            )

        kwargs: dict[str, Any] = {"model": resolved_model, "api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        if model_info is not None:
            kwargs["model_info"] = model_info

        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        elif settings.openai_max_tokens is not None:
            kwargs["max_tokens"] = settings.openai_max_tokens
        elif base_url and "openrouter.ai" in base_url.lower():
            # Prevent OpenRouter from reserving full context on paid models while giving
            # free reasoning models enough headroom for thinking + structured JSON output.
            is_free_model = resolved_model == "openrouter/free" or resolved_model.endswith(":free")
            kwargs["max_tokens"] = 8192 if is_free_model else 4096

        return OpenAIChatCompletionClient(**kwargs)
