import os
from autogen_ext.models.openai import OpenAIChatCompletionClient
from autogen_core.models import ModelInfo
from dotenv import load_dotenv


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


class ModelFactory:
    """Factory to create model client instances."""

    @staticmethod
    def get_model(model: str = "gpt-4o-mini", max_tokens: int | None = None):
        """
        Create an AutoGen OpenAI-compatible chat client.

        This project primarily uses `OPENAI_API_KEY`, but it can also talk to
        OpenAI-compatible providers (OpenRouter/Ollama) by using env vars:
        - `OPENAI_BASE_URL` (e.g. OpenRouter: https://openrouter.ai/api/v1)
        - `OPENAI_MODEL`    (provider-specific model id)
        """
        load_dotenv()

        # Allow swapping the model via environment variables (useful for OpenRouter/Ollama).
        model = (
            os.environ.get("OPENAI_MODEL")
            or os.environ.get("OPENROUTER_MODEL")
            or os.environ.get("OLLAMA_MODEL")
            or model
        )

        # Ensure the API key is available
        if not os.environ.get("OPENAI_API_KEY"):
            raise EnvironmentError(
                "OPENAI_API_KEY not set. Export it in your environment or add it to a .env file."
            )

        api_key = os.environ.get("OPENAI_API_KEY")
        base_url = (
            os.environ.get("OPENAI_BASE_URL")
            or os.environ.get("OPENROUTER_BASE_URL")
            or os.environ.get("OLLAMA_BASE_URL")
        )

        # Known OpenAI model prefixes — these are recognized natively by autogen_ext
        OPENAI_PREFIXES = ("gpt-", "o1", "o3", "text-", "davinci", "babbage", "curie", "ada")
        is_openai_model = any(model.startswith(p) for p in OPENAI_PREFIXES)

        # For non-OpenAI models (OpenRouter, Ollama, etc.), autogen_ext requires
        # an explicit model_info dict since it cannot look up capabilities automatically.
        model_info = None
        if not is_openai_model:
            model_info = ModelInfo(
                vision=_env_bool("MODEL_SUPPORTS_VISION", False),
                function_calling=_env_bool("MODEL_SUPPORTS_FUNCTION_CALLING", True),
                json_output=_env_bool("MODEL_SUPPORTS_JSON_OUTPUT", True),
                family=os.environ.get("MODEL_FAMILY", "unknown"),
                structured_output=_env_bool("MODEL_SUPPORTS_STRUCTURED_OUTPUT", True),
                context_window=_env_int("MODEL_CONTEXT_WINDOW", 128000),
            )

        kwargs = {"model": model, "api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        if model_info is not None:
            kwargs["model_info"] = model_info

        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        else:
            raw_max_tokens = os.environ.get("OPENAI_MAX_TOKENS") or os.environ.get("MODEL_MAX_TOKENS")
            if raw_max_tokens and raw_max_tokens.strip():
                kwargs["max_tokens"] = int(raw_max_tokens.strip())
            elif base_url and "openrouter.ai" in base_url.lower():
                # Prevent OpenRouter from reserving the model's full 65k output limit against credits.
                kwargs["max_tokens"] = 4096

        return OpenAIChatCompletionClient(**kwargs)