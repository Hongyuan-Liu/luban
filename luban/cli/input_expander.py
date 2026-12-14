"""工作区输入展开辅助函数的 CLI 兼容重导出模块。

`@file/@dir` 引用展开与 `!command` 本地 Shell 执行的核心实现已收拢至
`luban.runtime.input_expander`，以便 CLI 与 Web 等多端复用。本模块保留原有
`luban.cli.input_expander` 导入路径，直接重导出以下函数，避免调用方改动导入语句：
- `list_workspace_paths`：遍历工作区文件与目录列表供补全使用；
- `expand_at_references`：将输入中的 `@文件/@目录` 展开为上下文文本；
- `run_local_shell`：在工作区目录下执行本地 Shell 命令；
- `format_shell_context`：将本地 Shell 命令输出格式化为可附带到下一轮对话的上下文。
"""

from luban.runtime.input_expander import (
    expand_at_references,
    format_shell_context,
    list_workspace_paths,
    run_local_shell,
)

__all__ = [
    "expand_at_references",
    "format_shell_context",
    "list_workspace_paths",
    "run_local_shell",
]
