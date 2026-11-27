"""Chat model factory supporting custom `base_url` endpoints and fallback chains."""

from __future__ import annotations

import os
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables.fallbacks import RunnableWithFallbacks

from luban.config import ModelConfig


def _build_init_kwargs(config: ModelConfig) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if config.base_url:
        kwargs["base_url"] = config.base_url
    if config.api_key_env:
        api_key = os.environ.get(config.api_key_env)
        if api_key:
            kwargs["api_key"] = api_key
    if config.temperature is not None:
        kwargs["temperature"] = config.temperature
    if config.max_tokens is not None:
        kwargs["max_tokens"] = config.max_tokens
    if config.reasoning_effort is not None:
        kwargs["reasoning_effort"] = config.reasoning_effort
    return kwargs


def _init_model_or_hint(spec: str, kwargs: dict[str, Any]) -> Any:
    try:
        return init_chat_model(spec, **kwargs)
    except ImportError as exc:
        if spec.startswith("google_genai:"):
            raise ImportError(
                'Google Gemini 协议需要额外安装依赖：uv pip install "luban[google]" '
                "（或 pip install langchain-google-genai）"
            ) from exc
        raise


def create_chat_model(
    config: ModelConfig,
    *,
    model_override: str | None = None,
) -> BaseChatModel:
    """Create a configured `BaseChatModel` (with optional fallback chain via `.with_fallbacks`)."""
    primary_spec = (model_override or config.primary).strip()
    if not primary_spec:
        raise ValueError("Model identifier must not be empty.")

    kwargs = _build_init_kwargs(config)
    primary = cast(BaseChatModel, _init_model_or_hint(primary_spec, kwargs))

    fallback_specs = list(
        dict.fromkeys(
            spec.strip()
            for spec in config.fallbacks
            if spec.strip() and spec.strip() != primary_spec
        )
    )
    if not fallback_specs:
        return primary

    fallback_models = [_init_model_or_hint(spec, kwargs) for spec in fallback_specs]
    return cast(BaseChatModel, primary.with_fallbacks(fallback_models))


def unwrap_chat_model(
    model: BaseChatModel | RunnableWithFallbacks[Any, Any],
) -> tuple[BaseChatModel, list[BaseChatModel]]:
    """Split a `RunnableWithFallbacks` chain into `(primary_model, fallback_models)`.

    `deepagents.create_deep_agent()` requires a concrete `BaseChatModel` instance and
    handles fallback models via `ModelFallbackMiddleware`.
    """
    if isinstance(model, RunnableWithFallbacks):
        primary = cast(BaseChatModel, model.runnable)
        fallbacks = [cast(BaseChatModel, fb) for fb in model.fallbacks]
        return primary, fallbacks
    return model, []


class ModelFactory:
    """Object-oriented wrapper around `create_chat_model` for runtime model construction."""

    def __init__(self, config: ModelConfig) -> None:
        self._config = config

    def create(self, *, model_override: str | None = None) -> BaseChatModel:
        """Instantiate a chat model from the bound `ModelConfig`."""
        return create_chat_model(self._config, model_override=model_override)
