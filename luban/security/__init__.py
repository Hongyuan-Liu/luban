"""安全模块公开入口，统一导出威胁扫描、高危命令检测与人工审批能力。

背景与职责：
    智能体在读取外部文本、写入长期记忆以及执行终端命令时，可能面临提示词注入、
    敏感凭证泄露和高危系统命令误执行等风险。本包将这些防护能力按职责拆分为三个
    子模块，并在此集中导出对外接口：
    - `threat_scanner`：提供 `ThreatScanner`、`ThreatFinding` 和 `ScanScope`，
      用于扫描文本中的提示词注入、密钥泄露与持久化后门模式。
    - `command_detector`：提供 `DangerousCommandDetector`、`DangerMatch` 和
      `normalize_command`，用于规范化 shell 命令并按分类规则识别高危操作。
    - `approval`：提供 `ApprovalPolicy`，管理命令审批模式、会话级/永久白名单，
      并适配 DeepAgents/LangChain 的人工介入中断配置 `InterruptOnConfig`。
"""

from luban.security.approval import ApprovalPolicy
from luban.security.command_detector import (
    DangerMatch,
    DangerousCommandDetector,
    normalize_command,
)
from luban.security.threat_scanner import (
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
