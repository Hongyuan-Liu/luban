"""高危命令审批策略、会话级/永久白名单与 DeepAgents 人工介入中断适配器。

背景与职责：
    智能体调用 `execute` 工具执行 shell 命令时，需要区分日常安全命令与可能造成
    数据丢失或权限失控的高危命令。本模块基于 `DangerousCommandDetector` 实现三层
    审批模式（`prompt`、`auto_allow`、`deny_dangerous`）以及白名单放行机制，并
    将其封装为 LangChain/DeepAgents 可直接消费的 `InterruptOnConfig`。

核心设计：
    1. 环境变量导入期冻结：在模块加载时一次性读取 `LUBAN_YOLO` 或
       `DEEPAGENTS_HERMES_YOLO` 并固化到 `_ENV_YOLO_FROZEN`，避免运行期被代码篡改
       环境变量而绕过审批。
    2. 白名单通配符防拼接绕过：`_matches_patterns` 支持字面量精确匹配和 `fnmatch`
       通配符匹配，但会校验命令与规则中的 shell 控制操作符（如 `&&`、`;`、`|`、
       `$(` 等）是否一致，防止通配符顺带放行额外串联的命令。
    3. 会话级与永久白名单分层：会话级白名单保存在内存中按 `session_id` 隔离，
       永久白名单同步更新内存配置并在提供 `LubanPaths` 时写回 `config.yaml`。
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from langchain.agents.middleware import InterruptOnConfig
from langchain.agents.middleware.types import ToolCallRequest

from luban.config import LubanPaths, SecurityConfig, load_config, save_config
from luban.security.command_detector import (
    DangerMatch,
    DangerousCommandDetector,
    normalize_command,
)

_ENV_YOLO_FROZEN: bool = (
    os.environ.get("LUBAN_YOLO") or os.environ.get("DEEPAGENTS_HERMES_YOLO") or ""
).strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _extract_command(tool_call: Mapping[str, Any]) -> str:
    """从工具调用字典中提取待执行的 shell 命令字符串。

    Args:
        tool_call: 工具调用描述字典，通常包含 `"args"` 字段。

    Returns:
        提取出的命令字符串；若缺少 `args` 或 `command` 字段则返回空字符串。
    """
    args = tool_call.get("args")
    if not isinstance(args, Mapping):
        return ""
    raw = args.get("command", "")
    return raw if isinstance(raw, str) else ("" if raw is None else str(raw))


def _extract_session_id(runtime: Any) -> str:
    """从运行时上下文对象中按优先级提取当前会话标识。

    功能描述：
        依次尝试从 `runtime.config["configurable"]`、`runtime.context`（字典或对象
        属性）、`runtime` 直接属性以及 `runtime.execution_info.thread_id` 中读取
        `session_id` 或 `thread_id`，返回首个非空值的字符串形式。

    Args:
        runtime: LangChain/LangGraph 传入的运行时对象，可为 `None`。

    Returns:
        提取到的会话 ID 字符串；若均不存在则返回空字符串。
    """
    if runtime is None:
        return ""

    config = getattr(runtime, "config", None)
    if isinstance(config, Mapping):
        configurable = config.get("configurable")
        if isinstance(configurable, Mapping):
            candidate = configurable.get("session_id") or configurable.get("thread_id")
            if candidate:
                return str(candidate)

    context = getattr(runtime, "context", None)
    if isinstance(context, Mapping):
        candidate = context.get("session_id") or context.get("thread_id")
        if candidate:
            return str(candidate)
    elif context is not None:
        candidate = getattr(context, "session_id", None) or getattr(context, "thread_id", None)
        if candidate:
            return str(candidate)

    candidate = getattr(runtime, "session_id", None) or getattr(runtime, "thread_id", None)
    if candidate:
        return str(candidate)

    exec_info = getattr(runtime, "execution_info", None)
    if exec_info is not None:
        candidate = getattr(exec_info, "thread_id", None)
        if candidate:
            return str(candidate)

    return ""


_SHELL_CONTROL_RE = re.compile(r"&&|\|\||[;|&`\n]|\$\(|<\(|>\(")


def _matches_patterns(command: str, normalized: str, patterns: Sequence[str]) -> bool:
    """判断原始命令或规范化命令是否命中任意一条白名单规则。

    功能描述：
        对每条规则先尝试精确相等匹配；若不相等则使用 `fnmatch.fnmatchcase` 执行
        通配符匹配，并额外校验原始命令、规范化命令与规则三者包含的 shell 控制操作
        符序列（`_SHELL_CONTROL_RE`）完全一致，防止 `*` 等通配符吞掉额外拼接的命令
        链或子 shell 表达式。

    Args:
        command: 未经规范化的原始 shell 命令字符串。
        normalized: 经 `normalize_command` 处理后的命令字符串。
        patterns: 待比对的白名单规则序列（字面量或 fnmatch 通配符模式）。

    Returns:
        命中任意有效规则时返回 `True`，否则返回 `False`。
    """
    stripped = command.strip()
    stripped_ops = _SHELL_CONTROL_RE.findall(stripped)
    normalized_ops = _SHELL_CONTROL_RE.findall(normalized)
    for pattern in patterns:
        if stripped == pattern or normalized == pattern:
            return True
        if fnmatch.fnmatchcase(stripped, pattern) or fnmatch.fnmatchcase(normalized, pattern):
            pattern_ops = _SHELL_CONTROL_RE.findall(pattern)
            if stripped_ops == pattern_ops and normalized_ops == pattern_ops:
                return True
    return False


class ApprovalPolicy:
    """高危命令三层审批策略管理器与 `InterruptOnConfig` 适配器。

    负责依据安全配置、永久白名单、会话级白名单及高危命令检测结果决定命令是否放行，
    并在 `prompt` 模式下向 LangChain/DeepAgents 提供人工审批中断回调与描述文本。

    Attributes:
        config: 安全配置对象 `SecurityConfig`。
        paths: 项目路径集合 `LubanPaths`；非空时永久白名单变更会持久化到 `config.yaml`。
        detector: 用于识别高危 shell 命令的 `DangerousCommandDetector` 实例。
        yolo_mode: 是否开启无审批直接放行模式，由配置项或 `_ENV_YOLO_FROZEN` 决定。
        approval_mode: 审批策略模式，取值为 `"prompt"`、`"auto_allow"` 或 `"deny_dangerous"`。
    """

    def __init__(
        self,
        config: SecurityConfig,
        paths: LubanPaths | None = None,
        *,
        detector: DangerousCommandDetector | None = None,
    ) -> None:
        """初始化审批策略实例并加载初始永久白名单。

        Args:
            config: 安全配置对象，提供审批模式、`yolo_mode` 与永久白名单规则。
            paths: 可选的路径配置对象，用于将新增的永久白名单写入磁盘配置文件。
            detector: 可选的自定义高危命令检测器；未传入时创建默认实例。
        """
        self.config = config
        self.paths = paths
        self.detector = detector or DangerousCommandDetector()
        self.yolo_mode: bool = bool(config.yolo_mode or _ENV_YOLO_FROZEN)
        self.approval_mode: Literal["prompt", "auto_allow", "deny_dangerous"] = config.approval_mode
        self._permanent_patterns: list[str] = list(
            dict.fromkeys(p.strip() for p in config.allowed_command_patterns if p.strip())
        )
        self._session_patterns: dict[str, list[str]] = {}

    @property
    def permanent_patterns(self) -> tuple[str, ...]:
        """返回当前已加载的永久白名单规则元组。"""
        return tuple(self._permanent_patterns)

    def copy_runtime_approvals_from(self, other: ApprovalPolicy) -> None:
        """从另一个策略实例复制运行期已批准的会话级与永久白名单。

        功能描述：
            当运行过程中重建智能体实例时，用于保留旧 `ApprovalPolicy` 中已审批通过的
            会话级规则与永久规则，避免用户在同一会话里重复审批。

        Args:
            other: 作为复制来源的旧 `ApprovalPolicy` 实例。
        """
        for sid, patterns in other._session_patterns.items():
            for pat in patterns:
                self.approve_for_session(pat, session_id=sid)
        for pat in other._permanent_patterns:
            if pat not in self._permanent_patterns:
                self._permanent_patterns.append(pat)

    def session_patterns(self, session_id: str) -> tuple[str, ...]:
        """返回指定会话当前生效的白名单规则元组。

        Args:
            session_id: 目标会话标识。

        Returns:
            该会话已批准的命令或通配符规则元组；若无记录则返回空元组。
        """
        return tuple(self._session_patterns.get(session_id, ()))

    def is_dangerous(self, command: str) -> list[DangerMatch]:
        """检测命令中是否存在高危操作模式。

        Args:
            command: 待检测的 shell 命令字符串。

        Returns:
            所有命中的 `DangerMatch` 列表；无高危命中时返回空列表。
        """
        return self.detector.detect(command)

    def is_allowed(self, command: str, session_id: str = "") -> bool:
        """判断指定命令是否允许直接执行而无需进一步人工审批。

        功能描述：
            按以下顺序依次判定：
            1. 已开启 `yolo_mode` 或 `approval_mode == "auto_allow"` 时直接放行；
            2. 命令经 `normalize_command` 处理后为空时直接放行；
            3. 命中永久白名单或 `session_id` 对应的会话白名单时放行；
            4. 其余情况仅在 `is_dangerous(command)` 未命中任何高危规则时放行。

        Args:
            command: 待执行的 shell 命令字符串。
            session_id: 当前会话标识，用于查找会话级白名单，默认为空字符串。

        Returns:
            允许直接执行时返回 `True`，需要拦截或审批时返回 `False`。
        """
        if self.yolo_mode or self.approval_mode == "auto_allow":
            return True

        normalized = normalize_command(command)
        if not normalized:
            return True

        if _matches_patterns(command, normalized, self._permanent_patterns):
            return True

        session_list = self._session_patterns.get(session_id, ())
        if session_list and _matches_patterns(command, normalized, session_list):
            return True

        return not self.is_dangerous(command)

    def approve_for_session(self, pattern_or_cmd: str, session_id: str) -> None:
        """将命令或通配符规则加入指定会话的临时白名单。

        Args:
            pattern_or_cmd: 要放行的命令字面量或 `fnmatch` 通配符模式。
            session_id: 规则生效的目标会话标识。

        Raises:
            ValueError: 当 `pattern_or_cmd` 去除首尾空白后为空时抛出。
        """
        cleaned = pattern_or_cmd.strip()
        if not cleaned:
            raise ValueError("Approval pattern must not be empty.")
        patterns = self._session_patterns.setdefault(session_id, [])
        if cleaned not in patterns:
            patterns.append(cleaned)

    def approve_permanently(self, pattern: str) -> None:
        """将规则加入永久白名单，并在提供 `paths` 时持久化到 `config.yaml`。

        Args:
            pattern: 要永久放行的命令字面量或 `fnmatch` 通配符模式。

        Raises:
            ValueError: 当 `pattern` 去除首尾空白后为空时抛出。
        """
        cleaned = pattern.strip()
        if not cleaned:
            raise ValueError("Approval pattern must not be empty.")
        if cleaned not in self._permanent_patterns:
            self._permanent_patterns.append(cleaned)
        if cleaned not in self.config.allowed_command_patterns:
            self.config.allowed_command_patterns.append(cleaned)

        if self.paths is not None:
            persisted = load_config(self.paths)
            if cleaned not in persisted.security.allowed_command_patterns:
                persisted.security.allowed_command_patterns.append(cleaned)
                save_config(self.paths, persisted)

    def should_interrupt(self, request: ToolCallRequest) -> bool:
        """作为 `InterruptOnConfig(when=...)` 回调，判断是否应中断并请求人工审批。

        功能描述：
            仅当未启用 `yolo_mode`、当前处于 `prompt` 审批模式且待执行命令未被
            `is_allowed` 放行时返回 `True`。

        Args:
            request: LangChain 传入的工具调用请求对象。

        Returns:
            需要暂停工具调用等待人工审批时返回 `True`，否则返回 `False`。
        """
        if self.yolo_mode or self.approval_mode != "prompt":
            return False
        command = _extract_command(request.tool_call)
        session_id = _extract_session_id(request.runtime)
        return not self.is_allowed(command, session_id=session_id)

    def describe_command(
        self,
        request_or_tool_call: ToolCallRequest | Mapping[str, Any],
        state: Any = None,
        runtime: Any = None,
    ) -> str:
        """构造面向人工审批提示的可读命令与风险说明文本。

        功能描述：
            同时兼容直接传入 `ToolCallRequest` 以及 LangChain `HumanInTheLoopMiddleware`
            使用的 `(tool_call, state, runtime)` 三参数回调签名。若命令命中高危规则，
            会在返回文本中逐条列出规则分类、键名与原因。

        Args:
            request_or_tool_call: 工具调用请求对象或工具调用字典。
            state: 中间件传入的图状态对象（当前未使用，仅保留接口兼容）。
            runtime: 中间件传入的运行时对象（当前未使用，仅保留接口兼容）。

        Returns:
            格式化后的审批说明字符串。
        """
        del state, runtime
        tool_call = (
            request_or_tool_call
            if isinstance(request_or_tool_call, Mapping)
            else request_or_tool_call.tool_call
        )
        command = _extract_command(tool_call)
        matches = self.is_dangerous(command)
        if not matches:
            return f"Command execution requires approval:\n  Command: {command}"

        reasons = "\n".join(
            f"  - [{match.category}:{match.pattern_key}] {match.reason}" for match in matches
        )
        return (
            "Dangerous command requires approval:\n"
            f"  Command: {command}\n"
            f"  Matched rules:\n{reasons}"
        )

    def to_interrupt_on(self) -> dict[str, InterruptOnConfig] | None:
        """在 `prompt` 审批模式下构建面向 `execute` 工具的 `interrupt_on` 配置映射。

        Returns:
            包含 `"execute"` 对应 `InterruptOnConfig`（允许 `approve`、`edit`、`reject`
            三种人工决策）的字典；若开启了 `yolo_mode` 或审批模式不是 `"prompt"` 则返回
            `None`。
        """
        if self.yolo_mode or self.approval_mode != "prompt":
            return None
        return {
            "execute": InterruptOnConfig(
                allowed_decisions=["approve", "edit", "reject"],
                when=self.should_interrupt,
                description=self.describe_command,  # type: ignore[typeddict-item]
            )
        }
