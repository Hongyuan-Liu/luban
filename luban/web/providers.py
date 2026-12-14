"""模型服务商配置工具的兼容转发模块（实际实现已迁移至 `luban.config.providers`）。

背景与设计：
    模型服务商的持久化存储（`ProviderStore`）、默认预设列表（`DEFAULT_PROVIDERS`）以及远程
    模型列表拉取（`fetch_remote_models`）原本位于 Web 层，后为了同时供 CLI 与 Web 复用而
    迁移至 `luban.config.providers`。本文件保留旧的导入路径并原样重新导出所有公开符号，
    确保历史调用方和测试代码无需改动导入语句即可继续工作。
"""

from luban.config.providers import (
    DEFAULT_PROVIDERS,
    ProviderEntry,
    ProviderProtocol,
    ProviderStore,
    fetch_remote_models,
    split_model_spec,
)

__all__ = [
    "DEFAULT_PROVIDERS",
    "ProviderEntry",
    "ProviderProtocol",
    "ProviderStore",
    "fetch_remote_models",
    "split_model_spec",
]
