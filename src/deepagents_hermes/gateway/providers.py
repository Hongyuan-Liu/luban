"""Cherry Studio-style provider catalog store and remote model discovery."""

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

from deepagents_hermes.config import ModelConfig

logger = logging.getLogger(__name__)

ProviderProtocol = Literal["openai", "anthropic", "google_genai"]

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class ProviderEntry(BaseModel):
    """A configured model provider with endpoint, auto-mapped env var, and model list."""

    id: str
    name: str
    protocol: ProviderProtocol = "openai"
    base_url: str = ""
    api_key_env: str
    models: list[str] = Field(default_factory=list)
    builtin: bool = False
    requires_key: bool = True


DEFAULT_PROVIDERS: tuple[ProviderEntry, ...] = (
    ProviderEntry(
        id="mimo",
        name="小米 MiMo",
        protocol="openai",
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
        api_key_env="MIMO_API_KEY",
        models=["mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed", "mimo-v2.6-flash"],
        builtin=True,
    ),
    ProviderEntry(
        id="openai",
        name="OpenAI",
        protocol="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        models=["gpt-4o", "gpt-4o-mini", "o3-mini"],
        builtin=True,
    ),
    ProviderEntry(
        id="anthropic",
        name="Anthropic",
        protocol="anthropic",
        base_url="",
        api_key_env="ANTHROPIC_API_KEY",
        models=[
            "claude-sonnet-4-20250514",
            "claude-3-7-sonnet-latest",
            "claude-3-5-haiku-latest",
        ],
        builtin=True,
    ),
    ProviderEntry(
        id="deepseek",
        name="DeepSeek",
        protocol="openai",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        models=["deepseek-chat", "deepseek-reasoner"],
        builtin=True,
    ),
    ProviderEntry(
        id="gemini",
        name="Google Gemini",
        protocol="google_genai",
        base_url="",
        api_key_env="GOOGLE_API_KEY",
        models=["gemini-2.5-pro", "gemini-2.5-flash"],
        builtin=True,
    ),
    ProviderEntry(
        id="ollama",
        name="Ollama (本地)",
        protocol="openai",
        base_url="http://127.0.0.1:11434/v1",
        api_key_env="OLLAMA_API_KEY",
        models=["qwen2.5:14b", "llama3.3:latest"],
        builtin=True,
        requires_key=False,
    ),
)

_BUILTIN_IDS = frozenset(p.id for p in DEFAULT_PROVIDERS)


def make_provider_slug(name: str) -> str:
    """Derive a safe lowercase slug from a user-provided provider name."""
    cleaned = _NON_ALNUM_RE.sub("-", name.strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"custom-{int(time.time()) % 100000}"
    return cleaned[:48]


def derive_env_var(provider_id: str) -> str:
    """Derive a valid uppercase `.env` variable name for a custom provider."""
    upper = re.sub(r"[^A-Z0-9]+", "_", provider_id.upper()).strip("_") or "CUSTOM"
    return f"PROVIDER_{upper[:40]}_API_KEY"


def split_model_spec(primary: str) -> tuple[str, str]:
    """Split `'provider:model'` into `(protocol, model_id)`."""
    if ":" in primary:
        proto, _, model_id = primary.partition(":")
        return proto.strip(), model_id.strip()
    return "openai", primary.strip()


def _dedupe_models(models: list[str]) -> list[str]:
    return list(dict.fromkeys(m.strip() for m in models if m and m.strip()))


class ProviderStore:
    """JSON-backed Cherry Studio-style provider catalog persisted at `providers.json`."""

    def __init__(self, providers_file: Path) -> None:
        self.providers_file = Path(providers_file)

    def _read_raw(self) -> dict[str, ProviderEntry]:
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
        """Return merged builtin + custom providers, ensuring active config is represented."""
        saved = self._read_raw()
        ordered: list[ProviderEntry] = []
        seen: set[str] = set()
        for default_p in DEFAULT_PROVIDERS:
            if default_p.id in saved:
                merged = saved[default_p.id].model_copy(update={"builtin": True})
                ordered.append(merged)
            else:
                ordered.append(default_p.model_copy())
            seen.add(default_p.id)
        for pid, entry in saved.items():
            if pid not in seen:
                ordered.append(entry.model_copy(update={"builtin": False}))
                seen.add(pid)

        if active_model is not None:
            proto, model_id = split_model_spec(active_model.primary)
            matched = self.match_provider(ordered, active_model)
            if matched is not None and model_id and model_id not in matched.models:
                matched.models = [model_id, *matched.models]
            elif matched is None and model_id:
                env_var = active_model.api_key_env or derive_env_var("custom")
                ordered.append(
                    ProviderEntry(
                        id="active-custom",
                        name="当前自定义服务商",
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
        """Identify which provider owns *active_model* by env var, base_url, or protocol."""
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
        """Look up a provider by ID."""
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
        """Create and persist a new custom provider."""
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
    ) -> ProviderEntry | None:
        """Update an existing provider's metadata, endpoint, or model list."""
        entries = self.list_providers()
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
        """Delete a custom provider (builtin providers cannot be deleted)."""
        if provider_id in _BUILTIN_IDS:
            raise ValueError("内置服务商不可删除。")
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
    """Query a provider's `/models` endpoint and return `(sorted_model_ids, latency_ms)`."""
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
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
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
