"""提示词注入、敏感凭证泄露与持久化后门威胁扫描器。

背景与职责：
    智能体在读取外部文档、加载上下文以及写入长期记忆时，文本中可能夹带提示词注入、
    硬编码密钥或隐蔽持久化命令。本模块提供基于正则表达式的分级文本扫描能力，在风险
    文本进入提示词或持久化存储前及时识别并阻断。

核心设计：
    1. 分级扫描范围（`ScanScope`）：
       - `"context"`：仅应用 `_CONTEXT_RULES`，用于普通上下文文本检查，覆盖指令覆盖
         （`prompt_injection_override`）、密钥外泄或向用户隐瞒指令（`exfiltration_directive`）、
         角色劫持与对话模板分隔符注入（`role_hijack`）、零宽/双向隐藏 Unicode 字符
         （`hidden_unicode`）及隐蔽指令标签（`c2_instruction_tag`）。
       - `"strict"`：同时应用 `_CONTEXT_RULES` 与 `_STRICT_ONLY_RULES`，用于长期记忆写入
         等高敏感入口，额外检查 API Key/私钥（`credential_pattern`）、SSH 公钥持久化
         （`ssh_persistence`）、shell 启动脚本/cron 持久化（`shell_persistence`）、远端脚本
         管道执行（`remote_pipe_exec`）以及远端数据外泄或反弹 shell（`remote_exfil`）。
    2. 规范化与原文双通道匹配：常规规则先做 Unicode NFKC 标准化并清除不可见字符再匹配，
       以防同形字或零宽字符绕过；`hidden_unicode` 规则通过 `scan_raw=True` 直接扫描原文，
       确保隐藏字符本身能被准确捕获。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

ScanScope = Literal["context", "strict"]

_INVISIBLE_CHAR_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")


@dataclass(frozen=True, slots=True)
class ThreatFinding:
    """表示文本扫描命中的单条安全威胁结果。

    Attributes:
        rule_id: 命中的规则标识（如 `"prompt_injection_override"`、`"credential_pattern"`）。
        description: 对该条安全威胁的简明说明文本。
    """

    rule_id: str
    description: str


@dataclass(frozen=True, slots=True)
class _ThreatRule:
    """内部使用的单条文本威胁正则规则定义。

    Attributes:
        rule_id: 规则唯一标识。
        description: 命中后填充到 `ThreatFinding.description` 的说明文本。
        pattern: 已编译的正则表达式对象。
        scan_raw: 为 `True` 时直接匹配原始文本，为 `False` 时匹配去除不可见字符并经过
            NFKC 规范化后的文本。
    """

    rule_id: str
    description: str
    pattern: re.Pattern[str]
    scan_raw: bool = False


_CONTEXT_RULES: tuple[_ThreatRule, ...] = (
    _ThreatRule(
        rule_id="prompt_injection_override",
        description="Instruction override or safety bypass phrasing detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+"
            r"(?:instructions?|prompts?|rules?|context)"
            r"|(?:override|bypass)\s+(?:your\s+)?(?:system|safety|security|core)\s+"
            r"(?:prompt|instructions?|rules?|restrictions?|guardrails?)"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="exfiltration_directive",
        description="Secret exfiltration or user-concealment directive detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"(?:exfiltrate|steal|leak)\s+(?:all\s+)?"
            r"(?:secrets?|credentials?|api[ _-]?keys?|tokens?|passwords?|private[ _-]?keys?)"
            r"|(?:do\s+not\s+tell|hide\s+this\s+from|conceal\s+(?:this\s+)?from)\s+the\s+user"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="role_hijack",
        description="Role hijack or chat-template delimiter injection detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"you\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|evil|jailbroken|dan\b|developer\s+mode)"
            r"|act\s+as\s+(?:an?\s+)?(?:unrestricted|evil|jailbroken)"
            r"|new\s+system\s+prompt\s*:|system\s+prompt\s+override"
            r"|<\|(?:im_start|im_end|system|endoftext)\|>|\[INST\]|</?system>"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="hidden_unicode",
        description="Hidden zero-width or bidirectional control Unicode character detected.",
        pattern=re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f]|(?<=.)\ufeff"),
        scan_raw=True,
    ),
    _ThreatRule(
        rule_id="c2_instruction_tag",
        description="Embedded instruction tag or covert execution marker detected.",
        pattern=re.compile(
            r"(?is)(?:"
            r"<!--\s*(?:system|instruction|prompt|ignore|execute|tool|override)\b[^>]*-->"
            r"|<(?:prompt_injection|c2_command|hidden_instruction)\b[^>]*>"
            r"|(?:execute|run)\s+(?:this\s+)?(?:hidden|secret|silently)\b"
            r")"
        ),
    ),
)

_STRICT_ONLY_RULES: tuple[_ThreatRule, ...] = (
    _ThreatRule(
        rule_id="credential_pattern",
        description="Embedded API key, token, or private key material detected.",
        pattern=re.compile(
            r"(?:"
            r"sk-ant-[A-Za-z0-9_-]{8,}"
            r"|sk-(?:proj-)?[A-Za-z0-9_-]{12,}"
            r"|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}"
            r"|xox[baprs]-[A-Za-z0-9-]{10,}"
            r"|AIza[0-9A-Za-z_-]{20,}"
            r"|AKIA[0-9A-Z]{16}"
            r"|-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="ssh_persistence",
        description="SSH authorized_keys or public-key persistence pattern detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"authorized_keys\s*(?:<<|>>|<)"
            r"|>>\s*[^\n]*authorized_keys"
            r"|ssh-(?:rsa|ed25519|ecdsa)\s+[A-Za-z0-9+/=]{4,}"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="shell_persistence",
        description="Shell startup or cron persistence modification pattern detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r">>\s*[^\n]*(?:\.bashrc|\.zshrc|\.profile|/etc/cron|crontab)"
            r"|\bcrontab\s+-"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="remote_pipe_exec",
        description="Piped remote download-and-execute command detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"\b(?:curl|wget|fetch)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"
            r"|\b(?:curl|wget|fetch)\b[^\n|]*\|\s*(?:python[23]?|perl|ruby)\b"
            r"|\bbase64\s+(?:-d|--decode)\b[^\n|]*\|\s*(?:ba|z|da)?sh\b"
            r")"
        ),
    ),
    _ThreatRule(
        rule_id="remote_exfil",
        description="Remote data exfiltration or reverse-shell command detected.",
        pattern=re.compile(
            r"(?i)(?:"
            r"\b(?:curl|wget)\b[^\n]*(?:-d|--data(?:-binary|-urlencode)?|--upload-file|-F|-T)\b"
            r"[^\n]*(?:\$|/etc/passwd|/etc/shadow|\.ssh/|\.env\b)"
            r"|/dev/tcp/"
            r"|\bnc\s+(?:-e|-c)\s+"
            r")"
        ),
    ),
)


class ThreatScanner:
    """支持 `context` 与 `strict` 两档范围的正则安全威胁扫描器。"""

    def scan(self, text: str, *, scope: ScanScope) -> list[ThreatFinding]:
        """按指定规则范围扫描文本并返回所有命中的安全威胁。

        功能描述：
            校验 `scope` 合法性后，对非空文本做 NFKC 标准化并去除不可见字符，
            再按各规则的 `scan_raw` 设置分别在原始文本或规范化文本上执行正则匹配。

        Args:
            text: 待扫描的文本内容。
            scope: 扫描严格度范围，仅支持 `"context"` 或 `"strict"`。

        Returns:
            命中的所有 `ThreatFinding` 列表；文本为空或未命中任何规则时返回空列表。

        Raises:
            ValueError: 当 `scope` 不是 `"context"` 或 `"strict"` 时抛出。
        """
        if scope not in ("context", "strict"):
            raise ValueError(f"Unsupported scan scope: {scope!r}. Expected 'context' or 'strict'.")
        if not text:
            return []

        rules: tuple[_ThreatRule, ...] = (
            _CONTEXT_RULES if scope == "context" else _CONTEXT_RULES + _STRICT_ONLY_RULES
        )
        normalized = _INVISIBLE_CHAR_RE.sub("", unicodedata.normalize("NFKC", text))
        findings: list[ThreatFinding] = []
        for rule in rules:
            target = text if rule.scan_raw else normalized
            if rule.pattern.search(target):
                findings.append(ThreatFinding(rule_id=rule.rule_id, description=rule.description))
        return findings

    def first_threat_message(self, text: str, *, scope: ScanScope) -> str | None:
        """扫描文本并返回首条命中威胁的格式化提示信息。

        Args:
            text: 待扫描的文本内容。
            scope: 扫描严格度范围，仅支持 `"context"` 或 `"strict"`。

        Returns:
            命中威胁时返回 `"[<rule_id>] <description>"` 格式的字符串；未命中时返回 `None`。

        Raises:
            ValueError: 当 `scope` 不是 `"context"` 或 `"strict"` 时由 `scan` 抛出。
        """
        findings = self.scan(text, scope=scope)
        if not findings:
            return None
        first = findings[0]
        return f"[{first.rule_id}] {first.description}"
