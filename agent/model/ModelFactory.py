import os
from autogen_ext.models.openai import OpenAIChatCompletionClient
from autogen_core.models import ModelInfo
from dotenv import load_dotenv


class ModelFactory:
    """Factory to create model client instances."""

    @staticmethod
    def get_model(model: str = "gpt-4o-mini"):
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
                vision=False,
                function_calling=True,
                json_output=True,
                family="unknown",
                structured_output=True,
                context_window=128000,
            )

        kwargs = {"model": model, "api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        if model_info is not None:
            kwargs["model_info"] = model_info

        return OpenAIChatCompletionClient(**kwargs)