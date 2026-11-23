"""Shell command normalization and dangerous-command pattern detection."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_LINE_CONTINUATION_RE = re.compile(r"\\\r?\n")
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")


@dataclass(frozen=True, slots=True)
class DangerMatch:
    """Structured match describing why a shell command is considered dangerous."""

    category: str
    pattern_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class _CommandRule:
    category: str
    pattern_key: str
    reason: str
    pattern: re.Pattern[str]


_COMMAND_RULES: tuple[_CommandRule, ...] = (
    # recursive_delete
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
    # remote_pipe_exec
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
    # destructive_disk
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
    # unsafe_permissions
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
    # git_destructive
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
    # credential_access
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
    # system_control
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
    """Normalize unicode, strip invisible chars, and collapse whitespace for matching."""
    text = unicodedata.normalize("NFKC", command)
    text = _INVISIBLE_CHARS_RE.sub("", text)
    text = _LINE_CONTINUATION_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


class DangerousCommandDetector:
    """Categorized regex detector for dangerous shell commands."""

    def detect(self, command: str) -> list[DangerMatch]:
        """Return all matching danger rules for `command`."""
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
