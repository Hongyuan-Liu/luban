"""Shared pytest fixtures and deterministic offline fake chat model."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import Field, PrivateAttr

from deepagents_hermes.config.paths import HermesPaths, resolve_paths


def _extract_tool_name(
    tool_obj: dict[str, Any] | type | Callable[..., Any] | BaseTool,
) -> str | None:
    if isinstance(tool_obj, BaseTool):
        return tool_obj.name
    if isinstance(tool_obj, dict):
        fn = tool_obj.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            return fn["name"]
        if isinstance(tool_obj.get("name"), str):
            return tool_obj["name"]
        return None
    name = getattr(tool_obj, "name", None) or getattr(tool_obj, "__name__", None)
    return str(name) if name else None


class ScriptedFakeChatModel(BaseChatModel):
    """Deterministic scripted `BaseChatModel` that records outgoing message lists and bound tools."""

    responses: list[AIMessage] = Field(default_factory=list)
    recorded_calls: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tool_names: set[str] = Field(default_factory=set)
    model_name: str = "scripted-fake-model"
    _cursor: list[int] = PrivateAttr(default_factory=lambda: [0])

    @property
    def _llm_type(self) -> str:
        return "scripted-fake-chat-model"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    def _next_message(self, messages: list[BaseMessage]) -> AIMessage:
        self.recorded_calls.append(list(messages))
        idx = self._cursor[0]
        self._cursor[0] += 1
        if idx < len(self.responses):
            return self.responses[idx].model_copy()
        return AIMessage(content="")

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        return ChatResult(generations=[ChatGeneration(message=self._next_message(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        return ChatResult(generations=[ChatGeneration(message=self._next_message(messages))])

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        """Record bound tool names and return a shallow clone sharing responses/calls/cursor."""
        del tool_choice, kwargs
        for tool_obj in tools:
            name = _extract_tool_name(tool_obj)
            if name:
                self.bound_tool_names.add(name)
        clone = self.model_copy(
            update={
                "responses": self.responses,
                "recorded_calls": self.recorded_calls,
                "bound_tool_names": self.bound_tool_names,
            }
        )
        clone._cursor = self._cursor
        return clone


@pytest.fixture
def hermes_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an isolated temporary `DEEPAGENTS_HERMES_HOME` directory."""
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DEEPAGENTS_HERMES_HOME", str(home))
    return home


@pytest.fixture
def hermes_paths(hermes_home: Path) -> HermesPaths:
    """Provide initialized `HermesPaths` inside `hermes_home`."""
    paths = resolve_paths(base_dir=hermes_home)
    paths.ensure_dirs()
    return paths
