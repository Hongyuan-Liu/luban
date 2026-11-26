"""Configuration, path resolution, and logging public exports."""

from deepagents_hermes.config.loader import (
    get_config_value,
    load_config,
    load_env_secrets,
    redact_secrets,
    save_config,
    set_config_value,
    set_env_secret,
)
from deepagents_hermes.config.logging import (
    SecretRedactingFilter,
    SecretRedactingFormatter,
    setup_logging,
)
from deepagents_hermes.config.paths import (
    DEFAULT_HOME_DIR,
    ENV_HOME_VAR,
    HermesPaths,
    resolve_paths,
)
from deepagents_hermes.config.schema import (
    ContextConfig,
    GatewayConfig,
    HermesConfig,
    MCPServerConfig,
    MemoryConfig,
    ModelConfig,
    SecurityConfig,
    SkillsConfig,
    ToolsetsConfig,
)

__all__ = [
    "DEFAULT_HOME_DIR",
    "ENV_HOME_VAR",
    "ContextConfig",
    "GatewayConfig",
    "HermesConfig",
    "HermesPaths",
    "MCPServerConfig",
    "MemoryConfig",
    "ModelConfig",
    "SecretRedactingFilter",
    "SecretRedactingFormatter",
    "SecurityConfig",
    "SkillsConfig",
    "ToolsetsConfig",
    "get_config_value",
    "load_config",
    "load_env_secrets",
    "redact_secrets",
    "resolve_paths",
    "save_config",
    "set_config_value",
    "set_env_secret",
    "setup_logging",
]
