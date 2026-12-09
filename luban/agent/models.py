"""聊天模型构建工厂模块。

本模块负责将 Luban 的模型配置（`ModelConfig`）转化为可执行的 LangChain `BaseChatModel`
实例，并承接以下四类核心职责：

1. 多协议模型统一初始化：基于 `init_chat_model` 统一支持 OpenAI、Anthropic、Google Gemini
   以及自定义 `base_url` 的 OpenAI 兼容网关，透传温度、最大输出 Token、推理强度等参数。
2. 零配置优雅启动（Zero-Config Startup）：当用户尚未配置任何 API Key 时，在开启
   `allow_unconfigured=True` 后自动降级返回占位模型 `UnconfiguredChatModel`，确保 CLI 与
   Web Workbench 可先正常启动，直到用户真正发起对话轮次时才抛出 `ModelNotConfiguredError`
   并给出清晰的配置指引。
3. 备用模型回退链（Fallback Chain）组装与拆解：支持通过 `.with_fallbacks()` 串联多个
   备选模型，并提供 `unwrap_chat_model()` 将其拆回裸主模型与备选列表，以适配
   `deepagents.create_deep_agent()` 与 `ModelFallbackMiddleware`。
4. 友好错误诊断：识别各家 LLM SDK 抛出的缺失凭证异常，并在缺少可选依赖（如 Google Gemini
   所需的 `langchain-google-genai`）时输出可直接执行的安装命令提示。
"""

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
    """在未配置有效模型 API 凭证时尝试执行对话轮次所抛出的业务异常。

    上层运行入口（`AgentSessionRuntime`、CLI REPL、Web 服务端）会显式捕获该异常，
    将其中的 `reason` 文本以友好提示的形式直接展示给用户，而非打印原始堆栈。
    """


class UnconfiguredChatModel(BaseChatModel):
    """用于零配置启动的占位 `BaseChatModel` 实现。

    功能描述：
        当本地尚未配置 API Key 时，由 `create_chat_model(..., allow_unconfigured=True)`
        返回本类实例。它实现了 `BaseChatModel` 最小接口（包含无副作用的 `bind_tools()`），
        使 DeepAgents / LangGraph 在启动阶段可以顺利完成工具绑定与状态图编译；
        只有当真正触发模型推理（`_generate` / `_agenerate`）时，才会抛出包含配置指引的
        `ModelNotConfiguredError`。

    Attributes:
        model_name: 记录用户原本尝试加载的模型标识（如 `"openai:gpt-4o"`），用于日志与状态展示。
        reason: 面向用户的详细配置引导文本，在触发推理时作为 `ModelNotConfiguredError` 消息抛出。
    """

    model_name: str = "unconfigured"
    reason: str = "尚未配置模型 API Key。"

    @property
    def _llm_type(self) -> str:
        """返回 LangChain 内部用于标识模型类型的固定名称。"""
        return "luban_unconfigured"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Any | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        """空实现工具绑定，直接返回自身。

        DeepAgents 构图阶段会向主模型和子 Agent 模型调用 `bind_tools()`；
        返回 `self` 可确保无 Key 状态下构图不报错，同时保持占位拦截能力不变。
        """
        del tools, tool_choice, kwargs
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """同步推理入口：直接拦截并抛出 `ModelNotConfiguredError`。"""
        del messages, stop, run_manager, kwargs
        raise ModelNotConfiguredError(self.reason)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """异步推理入口：直接拦截并抛出 `ModelNotConfiguredError`。"""
        del messages, stop, run_manager, kwargs
        raise ModelNotConfiguredError(self.reason)


# 各主流 LLM SDK（OpenAI / Anthropic / Google / ADC）在缺少 API Key 或默认凭证时
# 报错文案中常见的小写特征片段，用于跨厂商统一识别“未配置凭证”类异常。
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
    """判断捕获到的异常是否属于“缺少大模型提供商 API 凭证”错误。

    功能描述：
        不同厂商 SDK 在缺失凭证时抛出的异常类型并不统一（可能是 `OpenAIError`、
        `ValueError`、`DefaultCredentialsError` 等），本函数通过两级规则做兼容判断：
        1. 将异常消息转小写后，检查是否命中 `_CREDENTIAL_ERROR_MARKERS` 特征串；
        2. 若未直接命中，再检查异常类名是否为 `OpenAIError` / `AuthenticationError`
           且错误消息中包含 `"key"`。

    Args:
        exc: 初始化模型或校验凭据时捕获的异常对象。

    Returns:
        bool: 若判定为缺少 API 凭证则返回 `True`，否则返回 `False`。
    """
    msg = str(exc).lower()
    if any(marker in msg for marker in _CREDENTIAL_ERROR_MARKERS):
        return True
    cls_name = type(exc).__name__.lower()
    return cls_name in {"openaierror", "authenticationerror"} and "key" in msg


def format_unconfigured_hint(config: ModelConfig, primary_spec: str) -> str:
    """生成面向用户的模型 API Key 配置引导文案。

    功能描述：
        当主模型因缺少凭证降级为 `UnconfiguredChatModel` 时，根据配置与模型协议前缀
        推断缺失的环境变量名，并拼装包含 Web 可视化配置与 `.env` 手动配置两种途径的
        提示信息，方便用户无需查阅文档即可完成初始化。

    Args:
        config: 当前生效的模型配置对象（优先读取其中的 `api_key_env` 字段）。
        primary_spec: 主模型规范字符串（如 `"openai:gpt-4o"`、`"anthropic:claude-..."`）。

    Returns:
        str: 多行中文配置指引文本。
    """
    # 环境变量名推导优先级：显式配置 > 按厂商前缀推断 > 默认 OPENAI_API_KEY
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
    """从 `ModelConfig` 提取传递给 `init_chat_model()` 的关键字参数字典。

    功能描述：
        仅收集已显式配置的非空参数，避免向底层 SDK 传入 `None` 覆盖其默认值：
        - `base_url`: 自定义代理/兼容网关地址；
        - `api_key`: 当指定了 `api_key_env` 且对应环境变量非空时读取并显式注入；
          若环境变量未设置则不写入，交由对应厂商 SDK 走默认凭证检测并抛出标准异常；
        - `temperature` / `max_tokens` / `reasoning_effort`: 使用 `is not None` 判断，
          确保如 `temperature=0.0` 这类合法零值不会被误过滤。

    Args:
        config: Luban 模型配置对象。

    Returns:
        dict[str, Any]: 可直接解包传给 `init_chat_model(spec, **kwargs)` 的参数字典。
    """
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
    """调用 `init_chat_model()` 初始化单个模型，并在可选依赖缺失时补充安装提示。

    功能描述：
        `langchain-google-genai` 作为可选依赖声明在 `pyproject.toml` 的 `google` extra 中。
        当用户选用 `google_genai:` 协议但本地未安装该包时，拦截原始 `ImportError` 并替换为
        带安装命令的中文提示；其他导入错误保持原样向上抛出。

    Args:
        spec: LangChain 模型规范字符串（格式通常为 `"<provider>:<model_name>"`）。
        kwargs: 由 `_build_init_kwargs()` 构造的初始化参数。

    Returns:
        Any: 初始化完成的 LangChain 聊天模型实例。

    Raises:
        ImportError: 底层依赖包缺失时抛出（Google 协议附带中文安装提示）。
    """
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
    """根据 `ModelConfig` 创建主聊天模型，并按需串联备用模型回退链。

    功能描述：
        按以下四步完成模型构建：
        1. 确定主模型标识（优先使用 `model_override`，否则回退到 `config.primary`）并做非空校验；
        2. 构造初始化参数并实例化主模型；若 `allow_unconfigured=True` 且遇到缺失凭证异常，
           则优雅降级返回 `UnconfiguredChatModel`；
        3. 清洗 `config.fallbacks` 列表：去除空白项、去重（保持声明顺序）并排除与主模型相同的项；
        4. 逐一实例化备选模型（在 `allow_unconfigured=True` 下自动跳过缺凭证的备选模型），
           若存在可用备选模型则通过 `primary.with_fallbacks(fallback_models)` 返回回退链，
           否则直接返回主模型实例。

    Args:
        config: 模型配置对象（`ModelConfig`），核心字段包括：
            - `primary`: 默认主模型标识，格式为 `"<协议>:<模型名>"`（如 `"openai:gpt-4o"`）；
            - `fallbacks`: 备选回退模型标识列表，按顺序在主模型失败时兜底；
            - `base_url`: 可选自定义网关/代理地址；
            - `api_key_env`: 可选存放 API Key 的环境变量名；
            - `temperature` / `max_tokens` / `reasoning_effort`: 可选生成控制参数。
        model_override: 仅限关键字参数。可选的临时主模型标识（如 `"openai:gpt-4o-mini"`）。
            传入非空值时本次创建优先使用该模型替代 `config.primary`，但不会修改 `config` 本身，
            且仍复用 `config` 中的 `base_url`、凭证与生成参数；为 `None` 时使用 `config.primary`。
        allow_unconfigured: 仅限关键字参数，默认 `False`。控制缺少 API Key 凭证时的行为：
            - `False`：直接向上抛出底层 SDK 的凭证异常；
            - `True`（用于 CLI/Web 零配置启动）：主模型缺凭证时降级返回 `UnconfiguredChatModel`
              占位实例；若主模型正常但某个备选模型缺凭证，则自动跳过该备选模型继续构建。

    Returns:
        BaseChatModel: 裸 `BaseChatModel` 实例、`UnconfiguredChatModel` 占位实例，或由
        `.with_fallbacks()` 包装后的 `RunnableWithFallbacks`（按 `BaseChatModel` 类型导出）。

    Raises:
        ValueError: 当解析出的主模型标识为空字符串时抛出。
        ImportError: 当所选协议依赖的可选集成包未安装时抛出。
        Exception: 未开启 `allow_unconfigured` 或遇到非缺失凭证类错误时向上透传。
    """
    # 步骤 1：解析主模型标识，支持调用方临时覆写主模型
    primary_spec = (model_override or config.primary).strip()
    if not primary_spec:
        raise ValueError("Model identifier must not be empty.")

    # 步骤 2：构建公共参数并实例化主模型；若允许零配置且仅因缺少凭证失败，则降级为占位模型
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

    # 步骤 3：对备选模型做保序去重（利用 dict.fromkeys），并过滤空串及与主模型重复的项
    fallback_specs = list(
        dict.fromkeys(
            spec.strip()
            for spec in config.fallbacks
            if spec.strip() and spec.strip() != primary_spec
        )
    )
    if not fallback_specs:
        return primary

    # 步骤 4：依次实例化备选模型；零配置模式下跳过未配 Key 的备选项，避免拖垮已就绪的主模型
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
    """将可能带有回退链的模型对象拆解为 `(主模型, 备选模型列表)` 二元组。

    功能描述：
        `create_chat_model()` 在配置了 `fallbacks` 时会返回 `RunnableWithFallbacks`，
        但 `deepagents.create_deep_agent()` 要求传入具体的裸 `BaseChatModel` 实例
        （以便读取其 `profile` 元数据推算上下文窗口上限，以及直接调用 `bind_tools()`），
        同时通过 `ModelFallbackMiddleware` 接管模型失败回退。
        因此工厂层（`luban/agent/factory.py`）和运行时（`luban/runtime/session.py`）
        在组装 Agent 前会调用本函数完成解包。

    Args:
        model: 裸 `BaseChatModel` 或经过 `.with_fallbacks()` 包装的 `RunnableWithFallbacks`。

    Returns:
        tuple[BaseChatModel, list[BaseChatModel]]:
            第一个元素为裸主模型，第二个元素为按顺序排列的备选模型列表（无回退时为空列表）。
    """
    if isinstance(model, RunnableWithFallbacks):
        primary = cast(BaseChatModel, model.runnable)
        fallbacks = [cast(BaseChatModel, fb) for fb in model.fallbacks]
        return primary, fallbacks
    return model, []


class ModelFactory:
    """面向对象的模型构建工厂，对 `create_chat_model()` 做配置绑定封装。

    功能描述：
        将一份固定的 `ModelConfig` 缓存在实例内部，对外暴露简洁的 `create()` 方法，
        便于在测试、依赖注入或运行时按需多次实例化模型（并支持临时覆写主模型标识）。
    """

    def __init__(self, config: ModelConfig) -> None:
        """初始化工厂并绑定模型配置。

        Args:
            config: 后续调用 `create()` 时默认使用的 `ModelConfig` 实例。
        """
        self._config = config

    def create(self, *, model_override: str | None = None) -> BaseChatModel:
        """使用已绑定的 `ModelConfig` 实例化聊天模型。

        Args:
            model_override: 可选的临时主模型规范字符串，传入时优先于 `config.primary`。

        Returns:
            BaseChatModel: 创建完成的聊天模型（或带回退链的模型封装）。
        """
        return create_chat_model(self._config, model_override=model_override)
