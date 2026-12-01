"""Prompt-injection, credential, and persistence threat scanner."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

ScanScope = Literal["context", "strict"]

_INVISIBLE_CHAR_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")


@dataclass(frozen=True, slots=True)
class ThreatFinding:
    """Single security threat detected in scanned text."""

    rule_id: str
    description: str


@dataclass(frozen=True, slots=True)
class _ThreatRule:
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
    """Regex-based scanner for prompt injection, credential leaks, and persistence tricks."""

    def scan(self, text: str, *, scope: ScanScope) -> list[ThreatFinding]:
        """Scan `text` under either `context` or `strict` rule scope."""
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
        """Return a formatted message for the first finding, or `None` if clean."""
        findings = self.scan(text, scope=scope)
        if not findings:
            return None
        first = findings[0]
        return f"[{first.rule_id}] {first.description}"
