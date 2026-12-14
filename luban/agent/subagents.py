"""声明式 DeepAgents 子代理构造模块。

本模块负责构造 Luban 使用的各类 `SubAgent` 声明字典，包括覆盖内置通用子代理的
`general-purpose`，以及默认专职子代理 `researcher`、`reviewer` 和按需启用的 `worker`。

核心设计：
- 安全与策略一致：显式构造 `general-purpose` 覆盖 DeepAgents 内置版本，确保子代理
  同样受技能禁用列表、循环熔断、只读模式、危险命令拦截及人工确认规则约束；
- 职责与上下文隔离：`researcher` 和 `reviewer` 运行在独立隔离上下文中且仅开放只读
  文件与对应只读工具，避免污染主对话或误改工作区；
- 延迟后端绑定：在编译期才获取父代理虚拟文件系统后端的场景下，通过
  `_BackendAwareFilesystemMiddleware` 实现同名中间件槽位替换与延迟绑定。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from deepagents import SubAgent
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from luban.middleware import CommandDenyMiddleware, LoopGuardMiddleware, LubanSkillsMiddleware
from luban.security import ApprovalPolicy
from luban.tools import ToolContext, build_default_registry
from luban.tools.git_readonly_tool import create_git_inspect_tool

_READ_ONLY_FILESYSTEM_TOOLS = ["ls", "read_file", "glob", "grep"]
_RESEARCHER_DOMAIN_TOOLS = frozenset({"session_search", "web_fetch"})

_REVIEWER_SYSTEM_PROMPT = (
    "# Role\n"
    "You are an independent read-only code reviewer running in a clean, isolated context. "
    "You did not produce this work and MUST NOT defend the main agent's decisions.\n\n"
    "# Review Procedure\n"
    "1. Inspect the actual workspace changes and relevant files directly using `git_inspect` "
    "and read-only file tools (`ls`, `read_file`, `glob`, `grep`).\n"
    "2. Independently evaluate every requirement and acceptance criterion.\n"
    "3. Cite concrete `file:line` evidence for every claim and finding.\n"
    "4. Identify missing requirements, bugs, edge cases, regressions, and unintended side effects.\n"
    "5. Strictly separate **Blocking Issues** from **Non-blocking Suggestions**.\n"
    "6. Strictly read-only: NEVER attempt to modify files or run shell commands.\n\n"
    "# Output Format\n"
    "- **Verdict:** `PASS` | `REVISE` | `UNCERTAIN`\n"
    "- **Blocking Issues:** bullet list with `file:line` evidence (or `None`)\n"
    "- **Non-blocking Suggestions:** bullet list with `file:line` evidence (or `None`)\n"
    "- **Evidence Checked:** concise list of files/diffs inspected"
)


class _BackendAwareFilesystemMiddleware(FilesystemMiddleware):
    """支持延迟绑定父代理 `backend` 的 `FilesystemMiddleware` 子类。

    当声明只读子代理时暂未提供 `backend`，原生 `FilesystemMiddleware` 会默认绑定内存型
    `StateBackend` 且未实现 `BackendConsumer` 协议；该子类通过两项扩展补齐能力：
    1. 保持 `.name == "FilesystemMiddleware"`，触发 DeepAgents 同名槽位原地替换，
       将默认读写文件中间件整体替换为只读版本；
    2. 实现 `bind_backend()` 钩子，供 `create_deep_agent()` 在编译子代理前注入真实的
       工作区 `CompositeBackend` 并重新初始化工具。
    """

    @property
    def name(self) -> str:
        """返回与原生类一致的槽位名，确保框架按同名规则原地替换默认读写中间件。"""
        return "FilesystemMiddleware"

    def bind_backend(self, backend: BackendProtocol) -> None:
        """在子代理编译前接收父代理的真实 `backend`，并重新初始化文件系统工具。

        Args:
            backend: 由 `create_deep_agent()` 注入的父代理虚拟文件系统后端实例。
        """
        self._glob_executor.shutdown(wait=False)
        tools = list(self._enabled_tools) if self._enabled_tools is not None else None
        perms = list(self._permissions) if self._permissions else None
        super().__init__(backend=backend, tools=tools, permissions=perms)


def _build_read_only_fs_middleware(backend: BackendProtocol | None) -> FilesystemMiddleware:
    """构造只读文件系统中间件，仅暴露 `ls`/`read_file`/`glob`/`grep` 四个只读工具。

    当已提供 `backend` 时直接绑定到原生 `FilesystemMiddleware`；当 `backend` 为 `None`
    时返回 `_BackendAwareFilesystemMiddleware`，等待 `create_deep_agent()` 在编译子代理前
    延迟注入父代理的真实文件系统后端。

    Args:
        backend: 可选的虚拟文件系统后端实例；为 `None` 时启用延迟绑定模式。

    Returns:
        FilesystemMiddleware: 仅启用只读文件工具的中间件实例。
    """
    if backend is not None:
        return FilesystemMiddleware(
            backend=backend,
            tools=list(_READ_ONLY_FILESYSTEM_TOOLS),
        )
    return _BackendAwareFilesystemMiddleware(tools=list(_READ_ONLY_FILESYSTEM_TOOLS))


def build_general_purpose_subagent(
    *,
    model: BaseChatModel,
    backend: BackendProtocol,
    skill_sources: Sequence[str],
    approval_policy: ApprovalPolicy,
    disabled_skills: Sequence[str] = (),
    read_only_backend: bool = False,
    fallback_models: Sequence[BaseChatModel] = (),
    max_consecutive_tool_failures: int = 3,
) -> SubAgent:
    """显式构造 `general-purpose` 通用子代理，使其完整继承 Luban 的安全与技能策略。

    该函数用于覆写 DeepAgents 内置的默认通用子代理，避免子代理绕过主代理的安全边界，
    依次完成：
    1. 装配基础中间件（渐进披露技能过滤与软熔断循环护栏）；
    2. 按需追加只读文件系统限制、非交互高危命令拦截及备用模型降级中间件；
    3. 组装隔离模式（`mode="isolated"`）的 `SubAgent` 声明字典，并挂载 HITL 审批中断规则。

    Args:
        model: 子代理使用的主聊天模型实例（拆解后的裸 `BaseChatModel`）。
        backend: 与主代理共享的虚拟文件系统后端，用于读取技能与访问工作区。
        skill_sources: 按优先级排列的技能目录虚拟路径序列（如内置、扩展与用户技能目录）。
        approval_policy: 安全审批策略对象，控制高危命令拒绝拦截与 HITL 人工确认规则。
        disabled_skills: 需屏蔽的技能名称序列，确保子代理与主代理的禁用技能列表保持一致。
        read_only_backend: 是否启用纯只读模式；为 `True` 时用只读文件系统中间件覆盖默认槽位，
            仅开放 `ls`/`read_file`/`glob`/`grep`，移除写文件与 Shell 执行能力。
        fallback_models: 可选的备用模型列表；非空时自动挂载 `ModelFallbackMiddleware` 实现降级。
        max_consecutive_tool_failures: 连续工具调用失败熔断阈值，用于阻止子代理反复报错空转。

    Returns:
        SubAgent: 符合 DeepAgents 规范的通用子代理声明字典，传入 `create_deep_agent()` 后
        将按同名规则替换内置 `general-purpose` 子代理。
    """
    gp_middleware: list[AgentMiddleware] = [
        LubanSkillsMiddleware(
            backend=backend,
            sources=list(skill_sources),
            disabled_skills=list(disabled_skills),
        ),
        LoopGuardMiddleware(
            max_consecutive_failures=max_consecutive_tool_failures,
            raise_on_trip=False,
        ),
    ]

    if read_only_backend:
        gp_middleware.append(_build_read_only_fs_middleware(backend))
    if approval_policy.approval_mode == "deny_dangerous":
        gp_middleware.append(CommandDenyMiddleware(approval_policy))
    if fallback_models:
        gp_middleware.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))

    spec: SubAgent = {
        "name": GENERAL_PURPOSE_SUBAGENT["name"],
        "description": GENERAL_PURPOSE_SUBAGENT["description"],
        "system_prompt": GENERAL_PURPOSE_SUBAGENT["system_prompt"],
        "model": model,
        "skills": list(skill_sources),
        "middleware": gp_middleware,
        "mode": "isolated",
    }
    if (interrupt_on := approval_policy.to_interrupt_on()) is not None:
        spec["interrupt_on"] = interrupt_on
    return spec


def build_default_subagents(
    ctx: ToolContext,
    *,
    model: BaseChatModel,
    backend: BackendProtocol | None = None,
    enabled_toolsets: Sequence[str] | None = None,
    approval_policy: ApprovalPolicy | None = None,
    enable_fork_worker: bool = False,
    workspace_dir: Path | None = None,
    max_consecutive_tool_failures: int = 3,
) -> list[SubAgent]:
    """构造 Luban 默认的专职子代理列表（`researcher`、`reviewer` 及可选 `worker`）。

    该函数按角色分工装配专职子代理，解决主代理上下文污染、只读调研安全隔离与独立代码评审
    等工程问题，依次完成：
    1. 从默认工具注册表筛选只读调研工具，构造隔离型只读调研子代理 `researcher`；
    2. 按需绑定只读 `git_inspect` 工具，构造全新空白上下文的独立代码评审子代理 `reviewer`；
    3. 当 `enable_fork_worker=True` 时，追加继承父上下文并复用前缀缓存的分叉子代理 `worker`。

    Args:
        ctx: 领域工具上下文，封装配置、记忆存储、技能管理器与会话归档库，用于实例化
            `researcher` 可用的只读领域工具。
        model: 各子代理使用的主聊天模型实例（拆解后的裸 `BaseChatModel`）。
        backend: 可选的虚拟文件系统后端；提供时直接绑定到只读文件中间件，为 `None` 时改用
            `_BackendAwareFilesystemMiddleware` 在编译阶段延迟绑定父代理后端。
        enabled_toolsets: 可选的工具集白名单，限制参与构建的工具分组，从而同步约束
            `researcher` 实际可见的领域工具范围。
        approval_policy: 可选的安全审批策略对象，在启用 `enable_fork_worker` 时用于为
            `worker` 挂载非交互高危命令拦截（`CommandDenyMiddleware`）与 HITL 中断规则。
        enable_fork_worker: 是否额外启用分叉型执行子代理 `worker`（`mode="fork"`）；开启后
            子代理会继承父对话历史以复用父代理的 Prompt Cache 前缀，默认关闭。
        workspace_dir: 当前工作区根目录；非空时为 `reviewer` 挂载只读 `git_inspect` 工具以
            查看 `git status`/`diff`/`log`，为 `None` 时 `reviewer` 仅依赖只读文件工具。
        max_consecutive_tool_failures: 连续工具调用失败熔断阈值，供各子代理的
            `LoopGuardMiddleware` 在反复报错时触发软熔断（不直接崩掉父代理轮次）。

    Returns:
        list[SubAgent]: 子代理声明列表，默认包含 `[researcher, reviewer]`；当
        `enable_fork_worker=True` 时末尾追加 `worker`。
    """
    registry = build_default_registry()
    available_tools = registry.build_tools(ctx, enabled_toolsets=enabled_toolsets)
    researcher_tools = [tool for tool in available_tools if tool.name in _RESEARCHER_DOMAIN_TOOLS]

    researcher: SubAgent = {
        "name": "researcher",
        "description": (
            "Isolated read-only researcher for broad, independent multi-source research "
            "(archived session history or public web docs). Do NOT use for routine local "
            "code reading, single-repo debugging, or looking up upstream PRs when working "
            "directly in a local repository."
        ),
        "system_prompt": (
            "You are a focused read-only research subagent. Investigate the workspace, "
            "archived sessions, and public documentation as requested, and return concise, "
            "cited findings without modifying files or running shell commands."
        ),
        "tools": researcher_tools,
        "model": model,
        "middleware": [
            _build_read_only_fs_middleware(backend),
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            ),
        ],
        "mode": "isolated",
    }

    reviewer_tools = [create_git_inspect_tool(workspace_dir)] if workspace_dir is not None else []
    reviewer: SubAgent = {
        "name": "reviewer",
        "description": (
            "Independent read-only code reviewer running in an isolated context to inspect "
            "git status/diffs/log and workspace files against acceptance criteria, reporting "
            "blocking issues, non-blocking suggestions, and a PASS/REVISE/UNCERTAIN verdict."
        ),
        "system_prompt": _REVIEWER_SYSTEM_PROMPT,
        "tools": reviewer_tools,
        "model": model,
        "middleware": [
            _build_read_only_fs_middleware(backend),
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            ),
        ],
        "mode": "isolated",
    }

    subagents: list[SubAgent] = [researcher, reviewer]
    if enable_fork_worker:
        worker_middleware: list[AgentMiddleware] = [
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            )
        ]

        if approval_policy is not None and approval_policy.approval_mode == "deny_dangerous":
            worker_middleware.append(CommandDenyMiddleware(approval_policy))

        worker: SubAgent = {
            "name": "worker",
            "description": (
                "Forked subagent inheriting the parent's conversation context to execute "
                "focused subtasks while reusing the parent's cached prompt prefix."
            ),
            "system_prompt": (
                "Execute the delegated subtask using the inherited conversation context "
                "and report concise results and verification evidence."
            ),
            "model": model,
            "middleware": worker_middleware,
            "mode": "fork",
        }
        if (
            approval_policy is not None
            and (interrupt_on := approval_policy.to_interrupt_on()) is not None
        ):
            worker["interrupt_on"] = interrupt_on
        subagents.append(worker)

    return subagents
