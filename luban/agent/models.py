"""Chat model factory supporting custom `base_url` endpoints and fallback chains."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any, cast

from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable
from langchain_core.runnables.fallbacks import RunnableWithFallbacks
from langchain_core.tools import BaseTool

from luban.config import ModelConfig


class ModelNotConfiguredError(RuntimeError):
    """Raised when a chat turn runs before any valid model API credentials are configured."""


class UnconfiguredChatModel(BaseChatModel):
    """Placeholder `BaseChatModel` allowing CLI/Web startup without API credentials."""

    model_name: str = "unconfigured"
    reason: str = "尚未配置模型 API Key。"

    @property
    def _llm_type(self) -> str:
        return "luban_unconfigured"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Any | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        del tools, tool_choice, kwargs
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        del messages, stop, run_manager, kwargs
        raise ModelNotConfiguredError(self.reason)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        del messages, stop, run_manager, kwargs
        raise ModelNotConfiguredError(self.reason)


_CREDENTIAL_ERROR_MARKERS: tuple[str, ...] = (
    "missing credentials",
    "api_key",
    "api key",
    "openai_api_key",
    "anthropic_api_key",
    "google_api_key",
    "gemini_api_key",
    "default credentials were not found",
    "could not find credentials",
)


def is_missing_credentials_error(exc: Exception) -> bool:
    """Return True when `exc` indicates missing LLM provider API credentials."""
    msg = str(exc).lower()
    if any(marker in msg for marker in _CREDENTIAL_ERROR_MARKERS):
        return True
    cls_name = type(exc).__name__.lower()
    return cls_name in {"openaierror", "authenticationerror"} and "key" in msg


def format_unconfigured_hint(config: ModelConfig, primary_spec: str) -> str:
    """Build a concise user-facing setup hint for an unconfigured model."""
    env_hint = config.api_key_env
    if not env_hint:
        if primary_spec.startswith("anthropic:"):
            env_hint = "ANTHROPIC_API_KEY"
        elif primary_spec.startswith("google_genai:"):
            env_hint = "GOOGLE_API_KEY"
        else:
            env_hint = "OPENAI_API_KEY"
    return (
        f"尚未配置模型（{primary_spec}）的 API Key（缺少环境变量 {env_hint}）。\n"
        "请任选一种方式完成配置：\n"
        "  1. 运行 `luban web` 在浏览器设置页 → Provider 中可视化填入 API Key 和模型；\n"
        f"  2. 在 ~/.luban/.env 中写入 `{env_hint}=你的密钥`，然后直接发送消息。"
    )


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
    allow_unconfigured: bool = False,
) -> BaseChatModel:
    """Create a configured `BaseChatModel` (with optional fallback chain via `.with_fallbacks`)."""
    primary_spec = (model_override or config.primary).strip()
    if not primary_spec:
        raise ValueError("Model identifier must not be empty.")

    kwargs = _build_init_kwargs(config)
    try:
        primary = cast(BaseChatModel, _init_model_or_hint(primary_spec, kwargs))
    except Exception as exc:
        if allow_unconfigured and is_missing_credentials_error(exc):
            return UnconfiguredChatModel(
                model_name=primary_spec,
                reason=format_unconfigured_hint(config, primary_spec),
            )
        raise

    fallback_specs = list(
        dict.fromkeys(
            spec.strip()
            for spec in config.fallbacks
            if spec.strip() and spec.strip() != primary_spec
        )
    )
    if not fallback_specs:
        return primary

    fallback_models: list[Any] = []
    for spec in fallback_specs:
        try:
            fallback_models.append(_init_model_or_hint(spec, kwargs))
        except Exception as exc:
            if allow_unconfigured and is_missing_credentials_error(exc):
                continue
            raise
    if not fallback_models:
        return primary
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
