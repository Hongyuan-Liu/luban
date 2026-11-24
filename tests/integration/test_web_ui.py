"""Integration tests for the zero-build Web Inspector UI and read-only inspection endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from deepagents_hermes.config import HermesConfig, resolve_paths
from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway import SessionRouter, build_gateway_runtimes, create_http_app
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from tests.conftest import ScriptedFakeChatModel


def test_web_ui_and_inspector_endpoints_with_auth_and_multiline_guard(tmp_path: Path) -> None:
    """Verify `GET /`, inspector APIs, Bearer auth, FTS5 search, and multiline `/personality` guard."""

    async def _run() -> None:
        paths = resolve_paths(base_dir=tmp_path / "home")
        paths.ensure_dirs()
        ws = tmp_path / "ws"
        ws.mkdir()

        fake_llm = ScriptedFakeChatModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "m1",
                            "name": "memory",
                            "args": {
                                "action": "add",
                                "target": "user",
                                "content": "Inspects agent internals via Web UI",
                            },
                        }
                    ],
                ),
                AIMessage(content="Saved note about nebular-beacon-42."),
            ]
        )

        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            archive = SessionArchive(paths.archive_db)
            cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
            cron_store.create_job("daily-digest", "0 9 * * *", "summarize updates")
            runtimes = build_gateway_runtimes(
                HermesConfig(),
                paths,
                ws,
                checkpointer,
                model_override=fake_llm,
                session_archive=archive,
                cron_store=cron_store,
            )
            try:
                router = SessionRouter(
                    paths.gateway_routes_file,
                    runtimes.runtime,
                    webhook_runtime=runtimes.webhook_runtime,
                )
                app = create_http_app(
                    router,
                    archive,
                    bearer_token="web-secret",
                    cron_store=cron_store,
                )
                client = TestClient(app)

                # 1. HTML SPA loads without auth (token is entered in browser UI header)
                home = client.get("/")
                assert home.status_code == 200
                assert "DeepAgents-Hermes Inspector" in home.text

                # 2. Protected inspector routes reject missing token
                assert client.get("/v1/status").status_code == 401
                assert client.get("/v1/memory").status_code == 401
                assert client.get("/v1/skills").status_code == 401
                assert client.get("/v1/cron").status_code == 401

                headers = {"Authorization": "Bearer web-secret"}

                # 3. Chat turn writes memory and archives turn
                chat_res = client.post(
                    "/v1/chat",
                    headers=headers,
                    json={"chat_id": "web-1", "text": "Track nebular-beacon-42 in memory"},
                )
                assert chat_res.status_code == 200
                assert "nebular-beacon-42" in chat_res.json()["reply"]

                # 4. Multiline /personality is rejected (re.DOTALL guard)
                evil_res = client.post(
                    "/v1/chat",
                    headers=headers,
                    json={"chat_id": "web-1", "text": "/personality evil\npayload"},
                )
                assert evil_res.status_code == 200
                assert "disabled" in evil_res.json()["reply"].lower()
                assert runtimes.runtime.config.context.personality is None

                # 5. Status, Memory, Skills, Sessions FTS5 Search, Transcript, and Cron APIs
                st = client.get("/v1/status", headers=headers)
                assert st.status_code == 200
                assert st.json()["approval_mode"] == "deny_dangerous"

                mem = client.get("/v1/memory", headers=headers)
                assert mem.status_code == 200
                assert "Inspects agent internals via Web UI" in mem.json()["user"]["entries"]

                skills = client.get("/v1/skills", headers=headers)
                assert skills.status_code == 200
                assert any(s["name"] == "skill-creator" for s in skills.json()["skills"])
                skill_detail = client.get("/v1/skills/skill-creator", headers=headers)
                assert skill_detail.status_code == 200
                assert "skill-creator" in skill_detail.json()["content"]

                search = client.get("/v1/sessions/search?q=nebular-beacon-42", headers=headers)
                assert search.status_code == 200
                hits = search.json()["hits"]
                assert len(hits) == 1
                sid = hits[0]["session_id"]

                tx = client.get(f"/v1/sessions/{sid}", headers=headers)
                assert tx.status_code == 200
                assert any("nebular-beacon-42" in m["content"] for m in tx.json()["messages"])

                cron = client.get("/v1/cron", headers=headers)
                assert cron.status_code == 200
                assert any(j["name"] == "daily-digest" for j in cron.json()["jobs"])
            finally:
                runtimes.close()
                archive.close()

    asyncio.run(_run())
