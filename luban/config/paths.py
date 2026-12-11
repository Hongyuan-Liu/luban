"""Luban 运行时文件系统路径解析模块。

本模块集中管理 Luban 主目录及其下所有配置文件、密钥文件、长期记忆、技能目录、SQLite
状态库与日志目录的路径布局，避免各业务模块自行拼接目录导致路径不一致。

主目录优先级由高到低依次为：
1. 调用 `resolve_paths(base_dir)` 时显式传入的 `base_dir`；
2. 环境变量 `LUBAN_HOME`（兼容历史环境变量 `DEEPAGENTS_HERMES_HOME`）；
3. 默认用户主目录下的 `~/.luban`。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_HOME_VAR = "LUBAN_HOME"
_LEGACY_ENV_HOME_VAR = "DEEPAGENTS_HERMES_HOME"
DEFAULT_HOME_DIR = Path.home() / ".luban"


@dataclass(frozen=True, slots=True)
class LubanPaths:
    """Luban 运行时全部标准目录与文件路径的不可变集合。

    Attributes:
        home: Luban 运行时根目录（默认 `~/.luban`）。
        config_file: 主行为配置文件路径（`config.yaml`）。
        env_file: 密钥环境变量文件路径（`.env`）。
        soul_file: 人格与行为准则文件路径（`SOUL.md`）。
        memories_dir: 长期记忆文件所在目录（`memories/`）。
        memory_file: 项目与经验长期记忆文件路径（`memories/MEMORY.md`）。
        user_file: 用户画像与偏好记忆文件路径（`memories/USER.md`）。
        skills_dir: 用户自定义技能根目录（`skills/`）。
        state_dir: 运行时状态数据库与路由文件目录（`state/`）。
        checkpoints_db: LangGraph 会话检查点 SQLite 数据库路径（`state/checkpoints.sqlite`）。
        archive_db: 跨会话全文检索归档 SQLite 数据库路径（`state/archive.sqlite`）。
        gateway_routes_file: 网关路由状态文件路径（`state/gateway_routes.json`）。
        logs_dir: 运行日志文件目录（`logs/`）。
    """

    home: Path
    config_file: Path
    env_file: Path
    soul_file: Path
    memories_dir: Path
    memory_file: Path
    user_file: Path
    skills_dir: Path
    state_dir: Path
    checkpoints_db: Path
    archive_db: Path
    gateway_routes_file: Path
    logs_dir: Path

    @classmethod
    def from_home(cls, home: Path) -> LubanPaths:
        """以指定根目录 `home` 为基准构造完整的 `LubanPaths` 实例。

        Args:
            home: Luban 运行时根目录路径。

        Returns:
            LubanPaths: 所有子目录与标准文件路径均已派生完成的路径集合。
        """
        memories_dir = home / "memories"
        state_dir = home / "state"
        return cls(
            home=home,
            config_file=home / "config.yaml",
            env_file=home / ".env",
            soul_file=home / "SOUL.md",
            memories_dir=memories_dir,
            memory_file=memories_dir / "MEMORY.md",
            user_file=memories_dir / "USER.md",
            skills_dir=home / "skills",
            state_dir=state_dir,
            checkpoints_db=state_dir / "checkpoints.sqlite",
            archive_db=state_dir / "archive.sqlite",
            gateway_routes_file=state_dir / "gateway_routes.json",
            logs_dir=home / "logs",
        )

    def ensure_dirs(self) -> None:
        """确保所有运行时必需目录均已创建，目录已存在时保持幂等。"""
        for directory in (
            self.home,
            self.memories_dir,
            self.skills_dir,
            self.state_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def _resolve_base_dir(base_dir: Path | None = None) -> Path:
    """按参数优先、环境变量其次、默认主目录兜底的顺序解析 Luban 根目录。

    Args:
        base_dir: 可选的显式根目录路径；传入时直接展开 `~` 并返回。

    Returns:
        Path: 解析后的 Luban 根目录路径。
    """
    if base_dir is not None:
        return Path(base_dir).expanduser()
    env_home = os.environ.get(ENV_HOME_VAR) or os.environ.get(_LEGACY_ENV_HOME_VAR)
    if env_home:
        return Path(env_home).expanduser()
    return DEFAULT_HOME_DIR


def resolve_paths(base_dir: Path | None = None) -> LubanPaths:
    """解析当前生效的 Luban 根目录并构建对应的 `LubanPaths` 实例。

    Args:
        base_dir: 可选的显式根目录覆盖路径；为 `None` 时自动读取环境变量或回退到 `~/.luban`。

    Returns:
        LubanPaths: 当前运行环境对应的完整路径集合。
    """
    return LubanPaths.from_home(_resolve_base_dir(base_dir))
