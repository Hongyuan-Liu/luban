"""Security domain: threat scanning, dangerous command detection, and HITL approval."""

from deepagents_hermes.security.approval import ApprovalPolicy
from deepagents_hermes.security.command_detector import (
    DangerMatch,
    DangerousCommandDetector,
    normalize_command,
)
from deepagents_hermes.security.threat_scanner import (
    ScanScope,
    ThreatFinding,
    ThreatScanner,
)

__all__ = [
    "ApprovalPolicy",
    "DangerMatch",
    "DangerousCommandDetector",
    "ScanScope",
    "ThreatFinding",
    "ThreatScanner",
    "normalize_command",
]
