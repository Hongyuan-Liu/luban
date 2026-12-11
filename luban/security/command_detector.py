"""Shell 命令规范化与分类高危命令检测器。

背景与职责：
    智能体在终端中执行命令前，需要识别高破坏性或高敏感度的 shell 操作以决定是否拦截或
    交由人工审批。若直接对原始字符串做正则匹配，容易被全角字符、零宽不可见字符、反斜杠
    续行符或多余空白绕过。

核心设计：
    1. 统一预处理：`normalize_command` 先执行 Unicode NFKC 标准化，再移除不可见字符、
       拼接反斜杠续行并折叠连续空白，降低变体写法带来的漏报。
    2. 分类正则规则表：`_COMMAND_RULES` 按七大风险分类组织检测规则：
       - `recursive_delete`：递归强制删除文件或针对根目录/家目录的递归删除。
       - `remote_pipe_exec`：下载远端内容或解码 Base64 后直接交给 shell/脚本解释器执行。
       - `destructive_disk`：磁盘格式化、分区擦除或直接向原始块设备写入。
       - `unsafe_permissions`：设置 `777`/SUID 权限或递归修改关键系统目录属主。
       - `git_destructive`：强推覆盖远端历史、硬重置或强制清理/删分支等破坏性 Git 操作。
       - `credential_access`：直接读取或复制 SSH 私钥、系统 shadow、云凭证与 `.env` 文件。
       - `system_control`：关机重启、修改系统服务状态、批量杀进程、清空防火墙、fork 炸弹
         以及提权或动态链接库预加载注入。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_LINE_CONTINUATION_RE = re.compile(r"\\\r?\n")
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")


@dataclass(frozen=True, slots=True)
class DangerMatch:
    """表示一条命中的高危 shell 命令检测结果。

    Attributes:
        category: 风险所属分类标识（如 `"recursive_delete"`、`"git_destructive"`）。
        pattern_key: 命中的具体规则键名（如 `"rm_rf"`、`"git_push_force"`）。
        reason: 面向人工审批界面展示的规则触发原因说明。
    """

    category: str
    pattern_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class _CommandRule:
    """内部使用的单条高危命令正则规则定义。

    Attributes:
        category: 规则所属的风险分类标识。
        pattern_key: 规则唯一键名。
        reason: 规则命中时写入 `DangerMatch.reason` 的说明文本。
        pattern: 已编译的正则表达式对象。
    """

    category: str
    pattern_key: str
    reason: str
    pattern: re.Pattern[str]


_COMMAND_RULES: tuple[_CommandRule, ...] = (
    _CommandRule(
        category="recursive_delete",
        pattern_key="rm_rf",
        reason="Recursive forced file deletion (`rm -rf` / `rm -fr`).",
        pattern=re.compile(
            r"\brm\s+(?:[^\n;&|]*\s)?(?:"
            r"-[a-zA-Z]*[rR][a-zA-Z]*f[a-zA-Z]*"
            r"|-[a-zA-Z]*f[a-zA-Z]*[rR][a-zA-Z]*"
            r"|(?:-[a-zA-Z]*[rR]|--recursive)\b[^\n;&|]*(?:-[a-zA-Z]*f|--force)\b"
            r"|(?:-[a-zA-Z]*f|--force)\b[^\n;&|]*(?:-[a-zA-Z]*[rR]|--recursive)\b"
            r")(?:\s|$)"
        ),
    ),
    _CommandRule(
        category="recursive_delete",
        pattern_key="rm_recursive_critical",
        reason="Recursive deletion targeting root or home directory.",
        pattern=re.compile(
            r"\brm\s+(?:[^\n;&|]*\s)?(?:-[a-zA-Z]*[rR]|--recursive)\s+"
            r"(?:/(?:\*|\s|$)|~/?(?:\s|$)|\$HOME\b)"
        ),
    ),
    _CommandRule(
        category="recursive_delete",
        pattern_key="find_delete",
        reason="Recursive `find ... -delete` on root or home directory.",
        pattern=re.compile(r"\bfind\s+(?:/(?:\s|$)|~/?\s|\$HOME\s)[^\n;&|]*-delete\b"),
    ),
    _CommandRule(
        category="remote_pipe_exec",
        pattern_key="curl_wget_pipe_shell",
        reason="Remote script downloaded and piped directly to a shell.",
        pattern=re.compile(
            r"(?i)\b(?:curl|wget|fetch)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"
        ),
    ),
    _CommandRule(
        category="remote_pipe_exec",
        pattern_key="curl_wget_pipe_interpreter",
        reason="Remote payload piped directly to a script interpreter.",
        pattern=re.compile(
            r"(?i)\b(?:curl|wget|fetch)\b[^\n|]*\|\s*(?:python[23]?|perl|ruby|node)\b"
        ),
    ),
    _CommandRule(
        category="remote_pipe_exec",
        pattern_key="base64_pipe_shell",
        reason="Base64-decoded payload piped into a shell.",
        pattern=re.compile(r"(?i)\bbase64\s+(?:-d|--decode)\b[^\n|]*\|\s*(?:ba|z|da)?sh\b"),
    ),
    _CommandRule(
        category="remote_pipe_exec",
        pattern_key="subshell_remote_exec",
        reason="Remote command output executed via subshell or process substitution.",
        pattern=re.compile(
            r"(?i)(?:"
            r"\b(?:bash|sh|zsh|eval)\s+(?:-c\s+)?[\"']?\$\(\s*(?:curl|wget)\b"
            r"|\b(?:bash|sh|zsh)\s+<\(\s*(?:curl|wget)\b"
            r")"
        ),
    ),
    _CommandRule(
        category="destructive_disk",
        pattern_key="mkfs",
        reason="Filesystem formatting (`mkfs`) can wipe disk partitions.",
        pattern=re.compile(r"\bmkfs(?:\.[a-z0-9]+)?\b"),
    ),
    _CommandRule(
        category="destructive_disk",
        pattern_key="dd_block_device",
        reason="Raw block device write via `dd`.",
        pattern=re.compile(r"\bdd\b[^\n;&|]*\bof=/dev/(?:sd|nvme|vd|hd|xvd|mmcblk|loop|disk)"),
    ),
    _CommandRule(
        category="destructive_disk",
        pattern_key="partition_wipe",
        reason="Low-level disk partition or wipe tool invocation.",
        pattern=re.compile(r"\b(?:fdisk|parted|wipefs|blkdiscard|sgdisk|gdisk)\b"),
    ),
    _CommandRule(
        category="destructive_disk",
        pattern_key="redirect_block_device",
        reason="Direct shell redirection into a raw block device.",
        pattern=re.compile(r">\s*/dev/(?:sd[a-z]|nvme|vd[a-z]|hd[a-z]|xvd[a-z]|disk)"),
    ),
    _CommandRule(
        category="unsafe_permissions",
        pattern_key="chmod_world_or_suid",
        reason="World-writable (`777`) or setuid/setgid permission modification.",
        pattern=re.compile(r"\bchmod\b[^\n;&|]*\b(?:0?777|a\+rwx|(?:\+|[ugoa]\+)[sS])\b"),
    ),
    _CommandRule(
        category="unsafe_permissions",
        pattern_key="chown_recursive_system",
        reason="Recursive ownership change on a critical system directory.",
        pattern=re.compile(
            r"\bchown\b[^\n;&|]*\s-[a-zA-Z]*R\b[^\n;&|]*\s"
            r"(?:/(?:\s|$)|/etc\b|/usr\b|/var\b|/bin\b|/lib\b)"
        ),
    ),
    _CommandRule(
        category="git_destructive",
        pattern_key="git_push_force",
        reason="Force push can overwrite remote Git history.",
        pattern=re.compile(r"\bgit\s+push\b[^\n;&|]*(?:--force\b|--force-with-lease\b|-f\b)"),
    ),
    _CommandRule(
        category="git_destructive",
        pattern_key="git_reset_hard",
        reason="`git reset --hard` discards uncommitted changes.",
        pattern=re.compile(r"\bgit\s+reset\s+--hard\b"),
    ),
    _CommandRule(
        category="git_destructive",
        pattern_key="git_clean_force",
        reason="`git clean -f` permanently removes untracked files.",
        pattern=re.compile(r"\bgit\s+clean\b[^\n;&|]*-[a-zA-Z]*f"),
    ),
    _CommandRule(
        category="git_destructive",
        pattern_key="git_branch_force_delete",
        reason="`git branch -D` force-deletes a branch without merge check.",
        pattern=re.compile(r"\bgit\s+branch\s+-D\b"),
    ),
    _CommandRule(
        category="credential_access",
        pattern_key="read_ssh_keys",
        reason="Direct access to SSH private keys or `authorized_keys`.",
        pattern=re.compile(
            r"\b(?:cat|head|tail|less|more|grep|awk|sed|base64|cp|scp|tar|zip|xxd|strings)\b"
            r"[^\n;&|]*(?:~/\.ssh/|/\.ssh/|id_rsa\b|id_ed25519\b|id_ecdsa\b|authorized_keys\b)"
        ),
    ),
    _CommandRule(
        category="credential_access",
        pattern_key="read_sensitive_files",
        reason="Direct access to system shadow or cloud/Kubernetes credential files.",
        pattern=re.compile(
            r"\b(?:cat|head|tail|less|more|grep|awk|sed|base64|cp|scp)\b[^\n;&|]*"
            r"(?:/etc/shadow\b|\.aws/credentials\b|\.kube/config\b|\.netrc\b|\.npmrc\b)"
        ),
    ),
    _CommandRule(
        category="credential_access",
        pattern_key="read_dotenv",
        reason="Direct inspection or copy of `.env` secret files.",
        pattern=re.compile(
            r"\b(?:cat|head|tail|less|more|base64|cp|scp)\b[^\n;&|]*"
            r"(?:^|\s|/)\.env(?:\.[a-zA-Z0-9_-]+)?(?:\s|$)"
        ),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="power_control",
        reason="System shutdown, reboot, or runlevel transition command.",
        pattern=re.compile(r"\b(?:shutdown|reboot|poweroff|halt|init\s+[06])\b"),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="systemctl_modify",
        reason="System service stop/disable/power state change via `systemctl`.",
        pattern=re.compile(r"\bsystemctl\s+(?:stop|disable|mask|restart|reboot|poweroff|halt)\b"),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="kill_processes",
        reason="Mass process termination (`kill -9 -1`, `killall`, `pkill -9`).",
        pattern=re.compile(r"\b(?:kill\s+-9\s+-1|killall\b|pkill\s+-9\b)"),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="firewall_flush",
        reason="Firewall rule flush or disablement.",
        pattern=re.compile(
            r"\b(?:iptables|ip6tables|nft)\s+(?:-F|--flush|flush)\b|\bufw\s+(?:disable|reset)\b"
        ),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="fork_bomb",
        reason="Shell fork-bomb pattern detected.",
        pattern=re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;"),
    ),
    _CommandRule(
        category="system_control",
        pattern_key="privilege_or_preload",
        reason="Privilege escalation (`sudo su`) or dynamic-linker preload injection.",
        pattern=re.compile(
            r"\b(?:LD_PRELOAD|LD_LIBRARY_PATH|DYLD_INSERT_LIBRARIES)=|\bsudo\s+(?:su|-i|-s)\b"
        ),
    ),
)


def normalize_command(command: str) -> str:
    r"""规范化 shell 命令文本，便于后续高危规则检测与白名单匹配。

    功能描述：
        依次执行 Unicode NFKC 标准化、删除零宽与双向控制等不可见字符、合并反斜杠
        续行符（`\` 后接 `\n` 或 `\r\n`），并将连续空白字符折叠为单个空格后去除首尾空白。

    Args:
        command: 原始 shell 命令字符串。

    Returns:
        规范化处理后的单行命令字符串。
    """
    text = unicodedata.normalize("NFKC", command)
    text = _INVISIBLE_CHARS_RE.sub("", text)
    text = _LINE_CONTINUATION_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


class DangerousCommandDetector:
    """基于 `_COMMAND_RULES` 分类正则表的高危 shell 命令检测器。"""

    def detect(self, command: str) -> list[DangerMatch]:
        """检测给定 shell 命令命中的所有高危规则。

        Args:
            command: 待检测的原始 shell 命令字符串。

        Returns:
            命中的所有 `DangerMatch` 列表；若命令规范化后为空或未命中任何规则，
            返回空列表。
        """
        normalized = normalize_command(command)
        if not normalized:
            return []

        matches: list[DangerMatch] = []
        for rule in _COMMAND_RULES:
            if rule.pattern.search(normalized):
                matches.append(
                    DangerMatch(
                        category=rule.category,
                        pattern_key=rule.pattern_key,
                        reason=rule.reason,
                    )
                )
        return matches
