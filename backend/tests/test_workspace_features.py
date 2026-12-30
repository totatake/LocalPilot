"""Tests for workspace features: projects CRUD, preview detection, background servers, checkpoint diff preview, and overview SSE."""

from __future__ import annotations

import asyncio
import json
import socket
import urllib.request
from pathlib import Path

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.db import Database
from app.event_bus import EventBus
from app.git_checkpoint import create_checkpoint
from app.llm_client import LLMResponse
from app.main import create_app
from app.preview_detector import build_preview_item, extract_ports_from_text

from tests.conftest import FakeLLMClient


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_preview_detector_ansi_and_frameworks() -> None:
    vite_out = "\x1b[32m  ➜  Local:\x1b[0m   http://localhost:5173/app\n"
    assert extract_ports_from_text(vite_out) == [(5173, "/app")]

    uvicorn_out = "INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)\n"
    assert extract_ports_from_text(uvicorn_out) == [(8000, "/")]

    http_srv = "Serving HTTP on 0.0.0.0 port 8123 (http://0.0.0.0:8123/) ...\n"
    assert extract_ports_from_text(http_srv) == [(8123, "/")]

    express_out = "Server listening on port 3001\n"
    assert extract_ports_from_text(express_out) == [(3001, "/")]

    item_ts = build_preview_item(
        "cmd1",
        5173,
        "/app",
        tailscale_host="my-pc.tail1234.ts.net",
        preview_scheme="https",
        is_background=True,
    )
    assert item_ts["url"] == "https://my-pc.tail1234.ts.net:5173/app"
    assert item_ts["local_url"] == "http://localhost:5173/app"

    item_auto = build_preview_item("cmd2", 5173, "/", tailscale_host="", preview_scheme="http")
    assert item_auto["url"] == ""


async def test_projects_crud_and_restrictions(make_settings, tmp_path: Path, target_repo: Path) -> None:
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    proj_ok = allowed_dir / "proj_a"
    proj_ok.mkdir()
    proj_outside = tmp_path / "outside_proj"
    proj_outside.mkdir()

    settings = make_settings(allowed_project_roots=str(allowed_dir))
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Default project seeded from TARGET_PROJECT_DIR
            listed = (await client.get("/api/projects")).json()
            assert len(listed) == 1
            assert listed[0]["is_default"] is True
            assert listed[0]["path"] == str(target_repo.resolve())

            # Default project cannot be deleted
            del_def = await client.delete("/api/projects/default")
            assert del_def.status_code == 400

            # System directory rejected
            r_sys = await client.post("/api/projects", json={"path": "/etc"})
            assert r_sys.status_code in (400, 403)

            # Outside ALLOWED_PROJECT_ROOTS rejected
            r_out = await client.post("/api/projects", json={"path": str(proj_outside)})
            assert r_out.status_code == 403

            # Valid registration succeeds
            r_ok = await client.post(
                "/api/projects", json={"path": str(proj_ok), "name": "Project A"}
            )
            assert r_ok.status_code == 201
            pid = r_ok.json()["id"]
            assert r_ok.json()["name"] == "Project A"

            # Duplicate rejected
            r_dup = await client.post("/api/projects", json={"path": str(proj_ok)})
            assert r_dup.status_code == 409

            # Non-existent session project rejected
            r_bad_sess = await client.post("/api/sessions", json={"project_id": "missing-id"})
            assert r_bad_sess.status_code == 404

            # Session bound to Project A
            sess = (await client.post("/api/sessions", json={"project_id": pid})).json()
            assert sess["project_id"] == pid
            assert sess["project_path"] == str(proj_ok.resolve())

            # Filtered session listing works
            filtered = (await client.get(f"/api/sessions?project_id={pid}")).json()
            assert [s["id"] for s in filtered] == [sess["id"]]

            # Delete non-default project
            r_del = await client.delete(f"/api/projects/{pid}")
            assert r_del.status_code == 204


async def test_background_server_preview_detection_and_stop(
    make_settings, target_repo: Path
) -> None:
    from app.tools.command import execute_command, prepare_command

    port = _find_free_port()
    settings = make_settings(
        tailscale_host="home-pc.ts.net",
        preview_scheme="http",
        background_startup_wait_sec=5.0,
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            sess = (await client.post("/api/sessions", json={"title": "Preview test"})).json()
            sid = sess["id"]

            preview, err = prepare_command(
                target_repo,
                f"python3 -u -m http.server {port} --bind 127.0.0.1",
                workdir=".",
                background=True,
            )
            assert err is None and preview is not None

            llm_result, log_rec = await execute_command(
                db=app.state.db,
                event_bus=app.state.event_bus,
                session_id=sid,
                approval_id=None,
                preview=preview,
                tail_lines=20,
                preview_manager=app.state.preview_manager,
                tailscale_host=settings.tailscale_host,
                preview_scheme=settings.preview_scheme,
                startup_wait_sec=5.0,
            )
            assert "RUNNING" in llm_result
            assert f"http://home-pc.ts.net:{port}/" in llm_result
            assert app.state.preview_manager.is_active(log_rec.id) is True

            # Verify server is actually reachable after execute_command returned
            status_code = await asyncio.to_thread(
                lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).status
            )
            assert status_code == 200

            # Previews endpoint reflects active preview
            previews = (await client.get(f"/api/sessions/{sid}/previews")).json()
            assert len(previews) == 1
            assert previews[0]["port"] == port
            assert previews[0]["url"] == f"http://home-pc.ts.net:{port}/"
            assert previews[0]["active"] is True

            # Stop background server via API
            stop_resp = await client.post(f"/api/sessions/{sid}/commands/{log_rec.id}/stop")
            assert stop_resp.status_code == 200
            assert stop_resp.json()["stopped"] is True
            assert app.state.preview_manager.is_active(log_rec.id) is False


async def test_checkpoint_rollback_diff_preview_and_overview_sse(
    make_settings, target_repo: Path
) -> None:
    settings = make_settings()
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            sess = (await client.post("/api/sessions", json={"title": "CP diff"})).json()
            sid = sess["id"]

            # Take checkpoint before editing app.py
            cp_info = await create_checkpoint(target_repo, "cp-preview", "before edit")
            db: Database = app.state.db
            cp = await db.create_checkpoint(
                session_id=sid,
                git_ref=cp_info["git_ref"],
                commit_sha=cp_info["commit_sha"],
                tree_sha=cp_info["tree_sha"],
                reason="before edit",
                checkpoint_id="cp-preview",
            )

            orig = (target_repo / "app.py").read_text(encoding="utf-8")
            (target_repo / "app.py").write_text(orig.replace("Hello", "Hola"), encoding="utf-8")

            cp_diff = (await client.get(f"/api/sessions/{sid}/checkpoints/{cp.id}/diff")).json()
            assert cp_diff["total_files"] == 1
            assert cp_diff["files"][0]["path"] == "app.py"
            assert "+    return f'Hello, {name}!'" in cp_diff["files"][0]["diff"]
            assert "-    return f'Hola, {name}!'" in cp_diff["files"][0]["diff"]

            # Overview SSE receives unified cross-session event
            bus: EventBus = app.state.event_bus
            gen = bus.subscribe_overview()
            retry_frame = await anext(gen)
            assert retry_frame.startswith("retry:")
            await bus.publish(sid, "preview_url_detected", {"port": 5173})
            ev_frame = await asyncio.wait_for(anext(gen), timeout=1.0)
            await gen.aclose()

            lines = ev_frame.splitlines()
            assert not any(ln.startswith("event:") for ln in lines)
            data = json.loads([ln for ln in lines if ln.startswith("data: ")][0][6:])
            assert data["type"] == "preview_url_detected"
            assert data["session_id"] == sid
            assert data["payload"]["port"] == 5173
