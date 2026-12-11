"""模型服务商目录存储与远端模型列表发现模块。

本模块参考 Cherry Studio 风格的服务商目录管理方式，将用户自定义的模型服务商配置保存在
`providers.json` 中，自动为每个服务商派生安全的标识符与 `.env` 密钥变量名，并支持按
`openai`、`anthropic`、`google_genai` 三种协议请求远端 `/models` 接口拉取可用模型列表。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from luban.config.schema import ModelConfig

logger = logging.getLogger(__name__)

ProviderProtocol = Literal["openai", "anthropic", "google_genai"]

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class ProviderEntry(BaseModel):
    """单个模型服务商的配置记录模型。

    Attributes:
        id: 服务商唯一小写 slug 标识符（如 `"deepseek"` 或 `"active-custom"`）。
        name: 面向界面展示的服务商名称。
        protocol: 服务商使用的接口协议，取值为 `"openai"`、`"anthropic"` 或 `"google_genai"`。
        base_url: 可选的自定义 API 基础地址，空字符串表示使用协议默认官方地址。
        api_key_env: 对应存储在 `.env` 中的 API Key 环境变量名。
        models: 该服务商下已配置或发现的模型 ID 列表。
        builtin: 是否为内置预设服务商标记，用户持久化条目统一为 `False`。
        requires_key: 调用该服务商接口是否需要 API Key，默认 `True`。
    """

    id: str
    name: str
    protocol: ProviderProtocol = "openai"
    base_url: str = ""
    api_key_env: str
    models: list[str] = Field(default_factory=list)
    builtin: bool = False
    requires_key: bool = True


DEFAULT_PROVIDERS: tuple[ProviderEntry, ...] = ()


def make_provider_slug(name: str) -> str:
    """根据用户输入的服务商名称生成安全的小写 slug 标识符。

    将非字母数字字符折叠为连字符并去除首尾连字符；若清洗后为空则生成带时间戳后缀的
    `custom-<数字>` 兜底标识，最终截断至 48 个字符以内。

    Args:
        name: 用户输入的服务商展示名称。

    Returns:
        str: 符合 slug 规范的小写服务商 ID。
    """
    cleaned = _NON_ALNUM_RE.sub("-", name.strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"custom-{int(time.time()) % 100000}"
    return cleaned[:48]


def derive_env_var(provider_id: str) -> str:
    """根据服务商 ID 派生合法的大写 `.env` API Key 环境变量名。

    将非大写字母和数字字符替换为下划线，截取前 40 位并拼接为 `PROVIDER_<ID>_API_KEY`。

    Args:
        provider_id: 服务商唯一标识符。

    Returns:
        str: 符合环境变量命名规则的 API Key 变量名。
    """
    upper = re.sub(r"[^A-Z0-9]+", "_", provider_id.upper()).strip("_") or "CUSTOM"
    return f"PROVIDER_{upper[:40]}_API_KEY"


def split_model_spec(primary: str) -> tuple[str, str]:
    """将 `'协议:模型ID'` 格式的模型规格拆分为 `(protocol, model_id)` 元组。

    若输入字符串中不包含冒号，则默认协议为 `"openai"`。

    Args:
        primary: 配置中的主模型规格字符串，例如 `"anthropic:claude-sonnet-4-5"` 或 `"gpt-4o"`。

    Returns:
        tuple[str, str]: 去除首尾空白后的 `(protocol, model_id)` 二元组。
    """
    if ":" in primary:
        proto, _, model_id = primary.partition(":")
        return proto.strip(), model_id.strip()
    return "openai", primary.strip()


def _dedupe_models(models: list[str]) -> list[str]:
    """清洗模型 ID 列表中的空白项并在保持原有顺序的前提下完成去重。

    Args:
        models: 原始模型 ID 列表。

    Returns:
        list[str]: 去除空字符串与重复项后的模型 ID 列表。
    """
    return list(dict.fromkeys(m.strip() for m in models if m and m.strip()))


class ProviderStore:
    """基于 `providers.json` 文件的模型服务商目录持久化存储管理器。

    负责服务商列表的读取、原子写回、与当前激活 `ModelConfig` 的自动对齐，以及增删改查操作。

    Attributes:
        providers_file: 持久化服务商目录的 JSON 文件路径（通常为 `providers.json`）。
    """

    def __init__(self, providers_file: Path) -> None:
        """初始化服务商目录存储管理器。

        Args:
            providers_file: `providers.json` 的文件路径。
        """
        self.providers_file = Path(providers_file)

    def _read_raw(self) -> dict[str, ProviderEntry]:
        """从 `providers.json` 读取并校验所有已保存的服务商条目。

        文件不存在、读取失败或 JSON 损坏时返回空字典；遇到单条字段校验失败的条目会记录警告
        日志并跳过，避免单条脏数据影响整体读取。

        Returns:
            dict[str, ProviderEntry]: 以服务商 `id` 为键的合法条目字典。
        """
        if not self.providers_file.is_file():
            return {}
        try:
            data = json.loads(self.providers_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        raw_list = data.get("providers", []) if isinstance(data, dict) else []
        result: dict[str, ProviderEntry] = {}
        for item in raw_list:
            try:
                entry = ProviderEntry.model_validate(item)
                result[entry.id] = entry
            except ValidationError as exc:
                logger.warning(
                    "Skipping invalid provider entry in %s: %s", self.providers_file, exc
                )
                continue
        return result

    def _write_all(self, entries: list[ProviderEntry]) -> None:
        """将完整服务商条目列表以原子方式写入 `providers.json`。

        通过同目录临时文件写入、`fsync` 同步到磁盘和 `os.replace` 替换目标文件，异常时自动
        清理临时文件。

        Args:
            entries: 需要完整持久化保存的服务商条目列表。
        """
        self.providers_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"providers": [p.model_dump(mode="json") for p in entries]},
            indent=2,
            ensure_ascii=False,
        )
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.providers_file.parent,
                prefix=".providers.",
                suffix=".tmp",
                delete=False,
                encoding="utf-8",
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.providers_file)
        except BaseException:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def list_providers(self, active_model: ModelConfig | None = None) -> list[ProviderEntry]:
        """返回所有已配置的服务商列表，并确保当前激活的模型配置在列表中可见。

        功能描述：
            读取已保存的服务商条目；若传入 `active_model`，会尝试匹配其归属服务商：
            - 匹配成功且当前 `model_id` 不在该服务商列表中时，将其插入该服务商 `models` 首位；
            - 未匹配到任何已有服务商且 `active_model` 配置了 `base_url` 或 `api_key_env` 时，
              动态追加一条 `id="active-custom"` 的临时展示条目，方便界面呈现当前正在使用的服务。

        Args:
            active_model: 可选的当前生效 `ModelConfig`，用于在展示时补齐当前运行模型。

        Returns:
            list[ProviderEntry]: 整理后的服务商条目列表。
        """
        saved = self._read_raw()
        ordered: list[ProviderEntry] = [
            entry.model_copy(update={"builtin": False}) for entry in saved.values()
        ]

        if active_model is not None:
            proto, model_id = split_model_spec(active_model.primary)
            matched = self.match_provider(ordered, active_model)
            if matched is not None and model_id and model_id not in matched.models:
                matched.models = [model_id, *matched.models]
            elif (
                matched is None and model_id and (active_model.base_url or active_model.api_key_env)
            ):
                env_var = active_model.api_key_env or derive_env_var("custom")
                ordered.append(
                    ProviderEntry(
                        id="active-custom",
                        name="当前模型服务",
                        protocol=proto
                        if proto in ("openai", "anthropic", "google_genai")
                        else "openai",
                        base_url=active_model.base_url or "",
                        api_key_env=env_var,
                        models=[model_id],
                        builtin=False,
                    )
                )
        return ordered

    @staticmethod
    def match_provider(
        providers: list[ProviderEntry],
        active_model: ModelConfig,
    ) -> ProviderEntry | None:
        """按环境变量名、接口地址和协议优先级匹配 `active_model` 对应的服务商。

        匹配顺序依次为：`api_key_env` 精确一致 > 去除尾部 `/` 后的 `base_url` 一致 >
        `protocol` 一致且双方至少有一方未指定 `base_url`。

        Args:
            providers: 候选服务商条目列表。
            active_model: 当前激活的模型配置对象。

        Returns:
            ProviderEntry | None: 匹配到的首个服务商条目；未命中时返回 `None`。
        """
        proto, _ = split_model_spec(active_model.primary)
        if active_model.api_key_env:
            for p in providers:
                if p.api_key_env == active_model.api_key_env:
                    return p
        if active_model.base_url:
            norm_url = active_model.base_url.rstrip("/")
            for p in providers:
                if p.base_url and p.base_url.rstrip("/") == norm_url:
                    return p
        for p in providers:
            if p.protocol == proto and (not active_model.base_url or not p.base_url):
                return p
        return None

    def get_provider(
        self, provider_id: str, active_model: ModelConfig | None = None
    ) -> ProviderEntry | None:
        """按服务商 ID 查找对应的服务商条目。

        Args:
            provider_id: 待查找的服务商唯一标识符。
            active_model: 可选的当前生效 `ModelConfig`，会参与列表构造以支持查到临时激活条目。

        Returns:
            ProviderEntry | None: 找到的服务商条目，不存在时返回 `None`。
        """
        for p in self.list_providers(active_model):
            if p.id == provider_id:
                return p
        return None

    def create_provider(
        self,
        *,
        name: str,
        protocol: ProviderProtocol = "openai",
        base_url: str = "",
        models: list[str] | None = None,
        provider_id: str | None = None,
    ) -> ProviderEntry:
        """创建一条新的自定义模型服务商记录并持久化到 `providers.json`。

        自动校验名称非空与 `provider_id` 格式；若目标 ID 已存在，自动追加时间戳后缀避冲突，
        同时自动派生 `api_key_env` 并对初始模型列表去重。

        Args:
            name: 服务商展示名称，不能为空白字符串。
            protocol: 服务商接口协议，默认为 `"openai"`。
            base_url: 可选的自定义 API 基础地址。
            models: 可选的初始模型 ID 列表。
            provider_id: 可选的显式服务商 ID；省略时由 `name` 自动生成 slug。

        Returns:
            ProviderEntry: 创建并保存成功的服务商条目。

        Raises:
            ValueError: 服务商名称为空或生成的 ID 不符合 slug 格式规则时抛出。
        """
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("服务商名称不能为空。")
        pid = (provider_id or make_provider_slug(cleaned_name)).strip().lower()
        if not _SLUG_RE.match(pid):
            raise ValueError(f"无效的服务商 ID：{pid!r}")
        existing = self.list_providers()
        if any(p.id == pid for p in existing):
            pid = f"{pid[:40]}-{int(time.time()) % 10000}"

        entry = ProviderEntry(
            id=pid,
            name=cleaned_name,
            protocol=protocol,
            base_url=base_url.strip(),
            api_key_env=derive_env_var(pid),
            models=_dedupe_models(models or []),
            builtin=False,
        )
        existing.append(entry)
        self._write_all(existing)
        return entry

    def update_provider(
        self,
        provider_id: str,
        *,
        name: str | None = None,
        protocol: ProviderProtocol | None = None,
        base_url: str | None = None,
        models: list[str] | None = None,
        active_model: ModelConfig | None = None,
    ) -> ProviderEntry | None:
        """更新指定服务商的名称、协议、接口地址或模型列表并持久化保存。

        Args:
            provider_id: 待更新的服务商 ID。
            name: 可选的新服务商名称，传入时不能为空白字符串。
            protocol: 可选的新协议类型。
            base_url: 可选的新 API 基础地址。
            models: 可选的新模型 ID 列表，写入前会自动去重。
            active_model: 可选的当前激活 `ModelConfig`，用于定位包括临时条目在内的服务商。

        Returns:
            ProviderEntry | None: 更新后的服务商条目；若指定 `provider_id` 不存在则返回 `None`。

        Raises:
            ValueError: 传入的 `name` 去除空白后为空字符串时抛出。
        """
        entries = self.list_providers(active_model)
        for idx, existing in enumerate(entries):
            if existing.id != provider_id:
                continue
            updates: dict[str, Any] = {}
            if name is not None:
                cleaned = name.strip()
                if not cleaned:
                    raise ValueError("服务商名称不能为空。")
                updates["name"] = cleaned
            if protocol is not None:
                updates["protocol"] = protocol
            if base_url is not None:
                updates["base_url"] = base_url.strip()
            if models is not None:
                updates["models"] = _dedupe_models(models)
            updated = existing.model_copy(update=updates)
            entries[idx] = updated
            self._write_all(entries)
            return updated
        return None

    def delete_provider(self, provider_id: str) -> bool:
        """按服务商 ID 删除一条已配置的服务商记录。

        Args:
            provider_id: 待删除的服务商 ID。

        Returns:
            bool: 成功找到并删除返回 `True`，未找到对应 ID 返回 `False`。
        """
        entries = self.list_providers()
        remaining = [p for p in entries if p.id != provider_id]
        if len(remaining) == len(entries):
            return False
        self._write_all(remaining)
        return True


async def fetch_remote_models(
    *,
    protocol: ProviderProtocol,
    base_url: str,
    api_key: str | None,
    timeout: float = 12.0,
) -> tuple[list[str], int]:
    """请求远端服务商的模型列表接口，返回去重排序后的模型 ID 列表与耗时。

    功能描述：
        根据 `protocol` 拼接对应的远端列表端点与认证请求头：
        - `anthropic`: 请求 `<base_url>/v1/models`，附带 `anthropic-version` 与 `x-api-key`；
        - `google_genai`: 请求 `<base_url>/v1beta/models`，附带 `x-goog-api-key`；
        - `openai` 及其他兼容协议: 请求 `<base_url>/models`，附带 `Authorization: Bearer ...`。
        解析返回 JSON 中的 `data` 或 `models` 数组，提取 `id`/`name` 并去掉 `models/` 前缀，
        最后去重排序并连同毫秒级请求耗时一起返回。

    Args:
        protocol: 服务商协议类型（`"openai"`、`"anthropic"` 或 `"google_genai"`）。
        base_url: 服务商 API 基础地址；为空时自动回退到对应协议的官方默认域名。
        api_key: 用于认证的明文 API Key；为 `None` 或空串时不附带认证头。
        timeout: HTTP 请求超时秒数，默认 `12.0` 秒。

    Returns:
        tuple[list[str], int]: `(排序且去重后的模型 ID 列表, 请求耗时毫秒数)` 二元组。

    Raises:
        ValueError: 远端返回 HTTP 状态码大于等于 400 时抛出，并附带截断后的响应详情。
        httpx.HTTPError: 网络连接失败、超时或响应解析异常时向上抛出。
    """
    if protocol == "anthropic":
        url = f"{(base_url.strip() or 'https://api.anthropic.com').rstrip('/')}/v1/models"
        headers: dict[str, str] = {"anthropic-version": "2023-06-01"}
        if api_key:
            headers["x-api-key"] = api_key
    elif protocol == "google_genai":
        base = (base_url.strip() or "https://generativelanguage.googleapis.com").rstrip("/")
        url = f"{base}/v1beta/models"
        headers = {"x-goog-api-key": api_key} if api_key else {}
    else:
        base = (base_url.strip() or "https://api.openai.com/v1").rstrip("/")
        url = f"{base}/models"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        resp = await client.get(url, headers=headers)
    latency_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code >= 400:
        detail = resp.text[:240].strip()
        raise ValueError(f"远端返回 HTTP {resp.status_code}: {detail}")

    payload = resp.json()
    raw_items = payload.get("data") or payload.get("models") or []
    ids: list[str] = []
    for item in raw_items:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("name") or ""
            if isinstance(mid, str) and mid.strip():
                cleaned = mid.strip()
                cleaned = cleaned.removeprefix("models/")
                ids.append(cleaned)
    return sorted(dict.fromkeys(ids)), latency_ms


__all__ = [
    "DEFAULT_PROVIDERS",
    "ProviderEntry",
    "ProviderProtocol",
    "ProviderStore",
    "fetch_remote_models",
    "split_model_spec",
]
