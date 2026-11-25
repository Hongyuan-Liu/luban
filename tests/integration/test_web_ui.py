"""Integration tests for the zero-build Web Workbench UI and inspection/management endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from deepagents_hermes.config import HermesConfig, resolve_paths
from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway import SessionRouter, build_gateway_runtimes, create_http_app
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from tests.conftest import ScriptedFakeChatModel


def test_web_ui_and_inspector_endpoints_with_auth_and_multiline_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SPA/static assets, inspector & CRUD APIs, Bearer auth, FTS5, and `/personality` guard."""
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.delenv("WEB_TEST_MODEL_KEY", raising=False)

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

                # 1. HTML SPA and static assets load without auth; traversal is blocked
                home = client.get("/")
                assert home.status_code == 200
                assert "DeepAgents-Hermes Inspector" in home.text
                assert client.get("/static/styles.css").status_code == 200
                assert client.get("/static/markdown.js").status_code == 200
                assert client.get("/static/app.js").status_code == 200
                assert client.get("/static/..%2Fweb_ui.py").status_code == 404

                # 2. Protected inspector & CRUD routes reject missing token
                assert client.get("/v1/status").status_code == 401
                assert client.get("/v1/model").status_code == 401
                assert client.put("/v1/model", json={"primary": "openai:gpt-4o"}).status_code == 401
                assert client.get("/v1/memory").status_code == 401
                assert (
                    client.post("/v1/memory", json={"target": "memory", "content": "x"}).status_code
                    == 401
                )
                assert client.get("/v1/skills").status_code == 401
                assert (
                    client.post("/v1/skills", json={"name": "s1", "content": "x"}).status_code
                    == 401
                )
                assert client.get("/v1/cron").status_code == 401
                assert (
                    client.post(
                        "/v1/cron",
                        json={"name": "j", "schedule": "0 * * * *", "prompt": "hi"},
                    ).status_code
                    == 401
                )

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
                assert "已禁用" in evil_res.json()["reply"]
                assert runtimes.runtime.config.context.personality is None

                # 5. Status & Memory CRUD (add / replace / delete)
                st = client.get("/v1/status", headers=headers)
                assert st.status_code == 200
                assert st.json()["approval_mode"] == "deny_dangerous"
                assert st.json()["skills_count"] >= 1

                mem = client.get("/v1/memory", headers=headers)
                assert mem.status_code == 200
                assert "Inspects agent internals via Web UI" in mem.json()["user"]["entries"]

                added = client.post(
                    "/v1/memory",
                    headers=headers,
                    json={"target": "memory", "content": "Prefer pytest -W error"},
                )
                assert added.status_code == 200
                assert "Prefer pytest -W error" in added.json()["memory"]["entries"]

                replaced = client.put(
                    "/v1/memory",
                    headers=headers,
                    json={
                        "target": "memory",
                        "old_text": "Prefer pytest -W error",
                        "content": "Always run pytest -q -W error",
                    },
                )
                assert replaced.status_code == 200
                assert "Always run pytest -q -W error" in replaced.json()["memory"]["entries"]

                removed = client.request(
                    "DELETE",
                    "/v1/memory",
                    headers=headers,
                    json={"target": "memory", "old_text": "Always run pytest -q -W error"},
                )
                assert removed.status_code == 200
                assert "Always run pytest -q -W error" not in removed.json()["memory"]["entries"]

                # 6. Skills list / detail / create / edit / delete & builtin delete guard
                skills = client.get("/v1/skills", headers=headers)
                assert skills.status_code == 200
                assert any(s["name"] == "skill-creator" for s in skills.json()["skills"])
                skill_detail = client.get("/v1/skills/skill-creator", headers=headers)
                assert skill_detail.status_code == 200
                assert "skill-creator" in skill_detail.json()["content"]
                assert client.delete("/v1/skills/skill-creator", headers=headers).status_code == 400

                skill_body = "---\nname: web-demo\ndescription: Demo skill from UI.\n---\n\n# Steps\n1. Run.\n"
                created_sk = client.post(
                    "/v1/skills",
                    headers=headers,
                    json={"name": "web-demo", "content": skill_body},
                )
                assert created_sk.status_code == 200
                updated_sk = client.put(
                    "/v1/skills/web-demo",
                    headers=headers,
                    json={"content": skill_body + "2. Verify.\n"},
                )
                assert updated_sk.status_code == 200
                deleted_sk = client.delete("/v1/skills/web-demo", headers=headers)
                assert deleted_sk.status_code == 200

                # 7. Sessions FTS5 Search & Transcript
                search = client.get("/v1/sessions/search?q=nebular-beacon-42", headers=headers)
                assert search.status_code == 200
                hits = search.json()["hits"]
                assert len(hits) == 1
                sid = hits[0]["session_id"]

                tx = client.get(f"/v1/sessions/{sid}", headers=headers)
                assert tx.status_code == 200
                assert any("nebular-beacon-42" in m["content"] for m in tx.json()["messages"])

                # 8. Cron CRUD (list / create / toggle / delete)
                cron = client.get("/v1/cron", headers=headers)
                assert cron.status_code == 200
                assert any(j["name"] == "daily-digest" for j in cron.json()["jobs"])

                created_job = client.post(
                    "/v1/cron",
                    headers=headers,
                    json={
                        "name": "hourly-ping",
                        "schedule": "0 * * * *",
                        "prompt": "Check system status",
                    },
                )
                assert created_job.status_code == 200
                job_id = created_job.json()["job"]["id"]

                toggled = client.patch(
                    f"/v1/cron/{job_id}",
                    headers=headers,
                    json={"enabled": False},
                )
                assert toggled.status_code == 200
                assert toggled.json()["job"]["enabled"] is False

                deleted_job = client.delete(f"/v1/cron/{job_id}", headers=headers)
                assert deleted_job.status_code == 200

                # 9. Model config GET / PUT (hot-reload + config.yaml + 0600 .env without secret leak)
                m_get = client.get("/v1/model", headers=headers)
                assert m_get.status_code == 200
                assert m_get.json()["primary"] == "openai:gpt-4o"

                bad_env = client.put(
                    "/v1/model",
                    headers=headers,
                    json={
                        "primary": "openai:gpt-4o-mini",
                        "api_key_env": "bad key!",
                        "api_key_value": "sk-dummy",
                    },
                )
                assert bad_env.status_code == 400

                m_put = client.put(
                    "/v1/model",
                    headers=headers,
                    json={
                        "primary": "openai:gpt-4o-mini",
                        "fallbacks": ["openai:gpt-4o"],
                        "base_url": "http://127.0.0.1:9999/v1",
                        "api_key_env": "WEB_TEST_MODEL_KEY",
                        "api_key_value": "sk-web-test-secret-123456",
                        "temperature": 0.3,
                        "max_tokens": 2048,
                    },
                )
                assert m_put.status_code == 200
                m_body = m_put.json()
                assert m_body["primary"] == "openai:gpt-4o-mini"
                assert m_body["base_url"] == "http://127.0.0.1:9999/v1"
                assert m_body["api_key_configured"] is True
                assert "WEB_TEST_MODEL_KEY" in m_body["env_key_names"]
                assert "sk-web-test-secret-123456" not in m_put.text
                assert "sk-web-test-secret-123456" not in paths.config_file.read_text(
                    encoding="utf-8"
                )
                assert "WEB_TEST_MODEL_KEY=sk-web-test-secret-123456" in paths.env_file.read_text(
                    encoding="utf-8"
                )
                assert (paths.env_file.stat().st_mode & 0o777) == 0o600
                assert runtimes.runtime.config.model.primary == "openai:gpt-4o-mini"
                assert runtimes.webhook_runtime.config.model.primary == "openai:gpt-4o-mini"

                # 10. Cherry Studio-style Providers CRUD + Activate
                assert client.get("/v1/providers").status_code == 401
                p_list = client.get("/v1/providers", headers=headers)
                assert p_list.status_code == 200
                assert any(p["id"] == "mimo" for p in p_list.json()["providers"])

                p_created = client.post(
                    "/v1/providers",
                    headers=headers,
                    json={
                        "name": "My Proxy",
                        "protocol": "openai",
                        "base_url": "http://127.0.0.1:9998/v1",
                        "api_key": "sk-custom-proxy-secret-999",
                        "models": ["proxy-pro"],
                    },
                )
                assert p_created.status_code == 200
                pid = p_created.json()["provider_id"]
                assert "sk-custom-proxy-secret-999" not in p_created.text
                assert "sk-custom-proxy-secret-999" in paths.env_file.read_text(encoding="utf-8")

                p_activated = client.post(
                    f"/v1/providers/{pid}/activate",
                    headers=headers,
                    json={"model_id": "proxy-pro", "temperature": 0.2},
                )
                assert p_activated.status_code == 200
                assert p_activated.json()["active"]["primary"] == "openai:proxy-pro"
                assert runtimes.runtime.config.model.primary == "openai:proxy-pro"

                # Builtin provider delete is rejected; custom provider delete succeeds
                assert client.delete("/v1/providers/mimo", headers=headers).status_code == 400
                assert client.delete(f"/v1/providers/{pid}", headers=headers).status_code == 200
            finally:
                runtimes.close()
                archive.close()

    asyncio.run(_run())
