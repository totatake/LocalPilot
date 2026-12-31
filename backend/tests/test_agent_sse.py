"""E2E tests for Plan/Execute flow, approval/rejection gates, SSE Last-Event-ID replay, and restart recovery."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.db import Database
from app.event_bus import EventBus
from app.llm_client import LLMResponse, _ThinkTagSplitter
from app.main import create_app
from app.models import ApprovalStatus, SessionState

from tests.conftest import FakeLLMClient, make_tool_call


def test_think_tag_splitter_across_chunks() -> None:
    splitter = _ThinkTagSplitter()
    chunks = ["<thi", "nk>step 1 ", "step 2</th", "ink>Final answer"]
    emitted: list[tuple[str, str]] = []
    for c in chunks:
        emitted.extend(splitter.feed(c))
    emitted.extend(splitter.flush())

    reasoning = "".join(t for k, t in emitted if k == "reasoning")
    content = "".join(t for k, t in emitted if k == "content")
    assert reasoning == "step 1 step 2"
    assert content == "Final answer"


async def _wait_for_state(
    client: AsyncClient, session_id: str, expected: str, timeout: float = 5.0
) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout
    last = {}
    while asyncio.get_event_loop().time() < deadline:
        resp = await client.get(f"/api/sessions/{session_id}")
        resp.raise_for_status()
        last = resp.json()
        if last["state"] == expected:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for state '{expected}', last='{last.get('state')}'")


async def test_full_plan_approve_execute_reject_retry_and_sse_replay(
    make_settings, target_repo: Path
) -> None:
    settings = make_settings()
    fake_llm = FakeLLMClient(
        turns=[
            # Turn 1 (Plan mode): illegally try edit_file -> server must reject it
            LLMResponse(
                reasoning="Checking mode guard.",
                content="",
                tool_calls=[
                    make_tool_call(
                        "tc_bad_edit",
                        "edit_file",
                        {"path": "app.py", "old_str": "Hello", "new_str": "Hack"},
                    )
                ],
            ),
            # Turn 2 (Plan mode): read + create plan
            LLMResponse(
                content="",
                tool_calls=[
                    make_tool_call(
                        "tc_plan",
                        "update_plan",
                        {"content": "# Plan\n- [ ] Change greeting to Konnichiwa\n"},
                    )
                ],
            ),
            # Turn 3 (Plan mode): stop and ask user to approve
            LLMResponse(content="計画を作成しました。ご確認ください。", tool_calls=[]),
            # Turn 4 (Execute mode): propose edit (will be rejected by user with reason)
            LLMResponse(
                content="",
                tool_calls=[
                    make_tool_call(
                        "tc_edit_1",
                        "edit_file",
                        {
                            "path": "app.py",
                            "old_str": "Hello, {name}!",
                            "new_str": "Hey, {name}!",
                        },
                    )
                ],
            ),
            # Turn 5 (Execute mode): retry edit after rejection reason
            LLMResponse(
                content="",
                tool_calls=[
                    make_tool_call(
                        "tc_edit_2",
                        "edit_file",
                        {
                            "path": "app.py",
                            "old_str": "Hello, {name}!",
                            "new_str": "Konnichiwa, {name}!",
                        },
                    )
                ],
            ),
            # Turn 6 (Execute mode): run verification command
            LLMResponse(
                content="",
                tool_calls=[
                    make_tool_call(
                        "tc_cmd_1",
                        "run_command",
                        {"command": "python3 -c \"import app; print(app.greet('World'))\""},
                    )
                ],
            ),
            # Turn 7 (Execute mode): finish
            LLMResponse(content="完了しました。", tool_calls=[]),
        ]
    )

    app = create_app(settings=settings, llm_client=fake_llm)
    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Create session
            created = (await client.post("/api/sessions", json={"title": "Greeting change"})).json()
            sid = created["id"]
            assert created["state"] == "IDLE"

            # Send user message -> Plan mode -> WAITING_PLAN_APPROVAL
            resp = await client.post(
                f"/api/sessions/{sid}/messages", json={"content": "挨拶をKonnichiwaに変更して"}
            )
            assert resp.status_code == 202
            detail = await _wait_for_state(client, sid, "WAITING_PLAN_APPROVAL")
            assert "Konnichiwa" in detail["plan_markdown"]
            # Confirm illegal Plan-mode edit_file was blocked and file untouched
            assert "Hello, {name}!" in (target_repo / "app.py").read_text(encoding="utf-8")
            bad_tool_msgs = [
                m for m in detail["messages"] if m["tool_call_id"] == "tc_bad_edit"
            ]
            assert bad_tool_msgs and "NOT allowed in PLAN MODE" in bad_tool_msgs[0]["content"]

            # Capture midpoint event id before Execute phase for Last-Event-ID replay test
            mid_event_id = detail["latest_event_id"]
            assert mid_event_id > 0

            # Approve plan -> Execute -> WAITING_TOOL_APPROVAL (tc_edit_1)
            resp = await client.post(f"/api/sessions/{sid}/plan/approve")
            assert resp.status_code == 202
            detail = await _wait_for_state(client, sid, "WAITING_TOOL_APPROVAL")
            approval_1 = detail["pending_approval"]
            assert approval_1["tool_name"] == "edit_file"
            assert "+    return f'Hey, {name}!'" in approval_1["preview"]["diff"]

            # Reject tc_edit_1 with reason
            rj = await client.post(
                f"/api/sessions/{sid}/approvals/{approval_1['id']}/decision",
                json={"decision": "reject", "reason": "Use Konnichiwa instead of Hey"},
            )
            assert rj.status_code == 200
            assert rj.json()["status"] == "REJECTED"

            # Wait for retry edit approval (tc_edit_2)
            deadline = asyncio.get_event_loop().time() + 5.0
            approval_2 = None
            while asyncio.get_event_loop().time() < deadline:
                d = (await client.get(f"/api/sessions/{sid}")).json()
                pa = d.get("pending_approval")
                if pa and pa["id"] != approval_1["id"]:
                    approval_2 = pa
                    break
                await asyncio.sleep(0.05)
            assert approval_2 is not None
            assert "+    return f'Konnichiwa, {name}!'" in approval_2["preview"]["diff"]

            # Confirm LLM received the rejection reason
            turn5_msgs = fake_llm.calls[4]["messages"]
            assert any("Use Konnichiwa instead of Hey" in str(m.get("content", "")) for m in turn5_msgs)

            # Approve tc_edit_2 -> checkpoint created + file edited -> waits on tc_cmd_1
            ap2 = await client.post(
                f"/api/sessions/{sid}/approvals/{approval_2['id']}/decision",
                json={"decision": "approve"},
            )
            assert ap2.status_code == 200

            deadline = asyncio.get_event_loop().time() + 5.0
            approval_cmd = None
            while asyncio.get_event_loop().time() < deadline:
                d = (await client.get(f"/api/sessions/{sid}")).json()
                pa = d.get("pending_approval")
                if pa and pa["tool_name"] == "run_command":
                    approval_cmd = pa
                    break
                await asyncio.sleep(0.05)
            assert approval_cmd is not None
            assert "Konnichiwa, {name}!" in (target_repo / "app.py").read_text(encoding="utf-8")

            # Checkpoints endpoint should contain auto-checkpoint
            cps = (await client.get(f"/api/sessions/{sid}/checkpoints")).json()
            assert len(cps) >= 1

            # Approve command -> COMPLETED
            ap_cmd = await client.post(
                f"/api/sessions/{sid}/approvals/{approval_cmd['id']}/decision",
                json={"decision": "approve"},
            )
            assert ap_cmd.status_code == 200
            final = await _wait_for_state(client, sid, "COMPLETED")
            assert final["pending_approval"] is None

            # Command logs persisted
            cmds = (await client.get(f"/api/sessions/{sid}/commands")).json()
            assert len(cmds) == 1
            assert "Konnichiwa, World!" in cmds[0]["output"]

            # SSE Last-Event-ID replay test (unified {id, type, payload} format, no event: line)
            bus: EventBus = app.state.event_bus
            replayed: list[dict] = []
            gen = bus.subscribe(sid, last_event_id=mid_event_id)
            retry_frame = await anext(gen)
            assert retry_frame.startswith("retry:")
            while True:
                try:
                    frame = await asyncio.wait_for(anext(gen), timeout=0.2)
                except asyncio.TimeoutError:
                    break
                if frame.startswith("id: "):
                    frame_lines = frame.splitlines()
                    assert not any(ln.startswith("event:") for ln in frame_lines)
                    data_line = [ln for ln in frame_lines if ln.startswith("data: ")][0]
                    replayed.append(json.loads(data_line[6:]))
            await gen.aclose()

            assert len(replayed) > 0
            ids = [ev["id"] for ev in replayed]
            assert all(eid > mid_event_id for eid in ids)
            assert ids == sorted(ids)
            assert len(ids) == len(set(ids))
            event_types = {ev["type"] for ev in replayed}
            assert {"approval_requested", "approval_resolved", "checkpoint_created", "command_finished"} <= event_types
            assert all({"id", "type", "payload"} <= set(ev.keys()) for ev in replayed)

            # Verify rollback API reverts app.py back to Hello
            rb = await client.post(f"/api/sessions/{sid}/checkpoints/{cps[0]['id']}/rollback")
            assert rb.status_code == 200
            assert "Hello, {name}!" in (target_repo / "app.py").read_text(encoding="utf-8")


async def test_server_restart_recovery(make_settings, target_repo: Path) -> None:
    settings = make_settings()

    # Seed DB simulating a crash: one session stuck in EXECUTING, one in WAITING_TOOL_APPROVAL
    db = Database(settings.database_file_path)
    await db.connect()
    s_exec = await db.create_session("Crashed mid-run")
    await db.update_session_state(s_exec.id, SessionState.EXECUTING)

    s_wait = await db.create_session("Waiting approval across restart")
    await db.add_message(s_wait.id, role="user", content="Edit README")
    tc = make_tool_call(
        "tc_restart_edit",
        "edit_file",
        {
            "path": "README.md",
            "old_str": "# Sample Repo",
            "new_str": "# Sample Repo Updated",
        },
    )
    await db.add_message(s_wait.id, role="assistant", content="", tool_calls=[tc.to_openai_dict()])
    await db.update_session_plan(s_wait.id, "# Plan\n- [ ] Update README\n")
    approval = await db.create_approval(
        session_id=s_wait.id,
        tool_call_id=tc.id,
        tool_name="edit_file",
        arguments={"path": "README.md", "old_str": "# Sample Repo", "new_str": "# Sample Repo Updated"},
        preview={"path": "README.md", "diff": "+# Sample Repo Updated\n"},
    )
    await db.update_session_state(s_wait.id, SessionState.WAITING_TOOL_APPROVAL)
    await db.close()

    # Boot fresh app instance -> startup recovery runs
    fake_llm = FakeLLMClient(turns=[LLMResponse(content="再開後に完了しました。", tool_calls=[])])
    app = create_app(settings=settings, llm_client=fake_llm)
    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # EXECUTING session transitioned safely to ERROR
            d_exec = (await client.get(f"/api/sessions/{s_exec.id}")).json()
            assert d_exec["state"] == "ERROR"
            assert "restarted" in (d_exec["error_message"] or "").lower()

            # WAITING_TOOL_APPROVAL survived and resumes cleanly on approve!
            d_wait = (await client.get(f"/api/sessions/{s_wait.id}")).json()
            assert d_wait["state"] == "WAITING_TOOL_APPROVAL"
            assert d_wait["pending_approval"]["id"] == approval.id

            res = await client.post(
                f"/api/sessions/{s_wait.id}/approvals/{approval.id}/decision",
                json={"decision": "approve"},
            )
            assert res.status_code == 200
            assert res.json()["status"] == ApprovalStatus.APPROVED.value

            final = await _wait_for_state(client, s_wait.id, "COMPLETED")
            assert final["state"] == "COMPLETED"
            assert "# Sample Repo Updated" in (target_repo / "README.md").read_text(encoding="utf-8")


async def test_db_migration_from_legacy_schema(tmp_path: Path) -> None:
    import aiosqlite

    db_path = tmp_path / "legacy.db"
    async with aiosqlite.connect(str(db_path)) as conn:
        await conn.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                state TEXT NOT NULL,
                plan_markdown TEXT NOT NULL DEFAULT '',
                plan_version INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                reasoning TEXT NOT NULL DEFAULT '',
                tool_calls_json TEXT,
                tool_call_id TEXT,
                tool_name TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE command_logs (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                approval_id TEXT,
                command TEXT NOT NULL,
                workdir TEXT NOT NULL,
                status TEXT NOT NULL,
                exit_code INTEGER,
                output TEXT NOT NULL DEFAULT '',
                llm_output_tail TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT
            );
            INSERT INTO sessions VALUES ('s1', 'Old', 'IDLE', '', 0, NULL, '2026-01-01', '2026-01-01');
            INSERT INTO messages (session_id, role, content, created_at) VALUES ('s1', 'user', 'hi', '2026-01-01');
            INSERT INTO events (session_id, event_type, payload_json, created_at) VALUES ('s1', 'state_changed', '{"state":"IDLE"}', '2026-01-01');
            INSERT INTO command_logs (id, session_id, command, workdir, status, started_at) VALUES ('c1', 's1', 'echo ok', '.', 'COMPLETED', '2026-01-01');
            """
        )
        await conn.commit()

    db = Database(db_path)
    await db.connect()
    try:
        s = await db.get_session("s1")
        assert s is not None
        assert s.project_id == "default"
        assert s.project_path == ""
        assert s.model_name == ""
        assert s.plan_model_name is None
        assert s.max_agent_steps is None
        assert s.context_summary == ""
        assert s.messages[0].is_compressed is False

        events = await db.list_events_after("s1", 0)
        assert len(events) == 1
        assert events[0].type == "state_changed"
        assert events[0].payload == {"state": "IDLE"}

        cmd = await db.get_command_log("c1")
        assert cmd is not None
        assert cmd.is_background is False
        assert cmd.preview_urls == []

        projects = await db.list_projects()
        assert projects == []
    finally:
        await db.close()


async def test_event_bus_hook_and_fault_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "hook.db")
    await db.connect()
    try:
        session = await db.create_session("Hook test")
        bus = EventBus(db)
        seen: list[str] = []

        def broken_hook(_ev) -> None:
            raise RuntimeError("Push provider down")

        async def ok_hook(ev) -> None:
            seen.append(f"{ev.id}:{ev.type}")

        bus.register_hook(broken_hook)
        bus.register_hook(ok_hook)

        ev = await bus.publish(session.id, "preview_url_detected", {"url": "http://host:5173"})
        assert seen == [f"{ev.id}:preview_url_detected"]
    finally:
        await db.close()


async def test_parallel_sessions_per_session_models_and_context_compression(
    make_settings, target_repo: Path, tmp_path: Path
) -> None:
    import subprocess

    second_repo = tmp_path / "second_repo"
    second_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(second_repo), check=True, capture_output=True)
    (second_repo / "other.py").write_text("X = 1\n", encoding="utf-8")

    settings = make_settings()
    recorded_models: dict[str, list[str | None]] = {}
    barrier = asyncio.Event()
    started_count = 0

    class ConcurrentFakeLLM:
        async def complete(
            self,
            messages: list[dict],
            tools: list[dict],
            *,
            model: str | None = None,
            on_content_delta=None,
            on_reasoning_delta=None,
        ) -> LLMResponse:
            nonlocal started_count
            user_text = next((m["content"] for m in messages if m["role"] == "user"), "")
            key = "s1" if "SESSION_ONE" in user_text else "s2"
            recorded_models.setdefault(key, []).append(model)
            started_count += 1
            if started_count >= 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), timeout=3.0)
            return LLMResponse(content=f"Reply for {key}", tool_calls=[])

    app = create_app(settings=settings, llm_client=ConcurrentFakeLLM())
    async with LifespanManager(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            proj2 = (
                await client.post(
                    "/api/projects",
                    json={"path": str(second_repo), "name": "Second"},
                )
            ).json()

            s1 = (
                await client.post(
                    "/api/sessions",
                    json={
                        "title": "One",
                        "project_id": "default",
                        "model_name": "fast-exec-model",
                        "plan_model_name": "deep-plan-model",
                    },
                )
            ).json()
            s2 = (
                await client.post(
                    "/api/sessions",
                    json={
                        "title": "Two",
                        "project_id": proj2["id"],
                        "model_name": "alt-model",
                    },
                )
            ).json()

            assert s1["project_id"] == "default"
            assert s1["project_path"] == str(target_repo.resolve())
            assert s1["model_name"] == "fast-exec-model"
            assert s1["plan_model_name"] == "deep-plan-model"
            assert s2["project_id"] == proj2["id"]
            assert s2["project_path"] == str(second_repo.resolve())
            assert s2["model_name"] == "alt-model"

            # Launch both concurrently — barrier only releases if both run in parallel!
            r1, r2 = await asyncio.gather(
                client.post(f"/api/sessions/{s1['id']}/messages", json={"content": "SESSION_ONE"}),
                client.post(f"/api/sessions/{s2['id']}/messages", json={"content": "SESSION_TWO"}),
            )
            assert r1.status_code == 202 and r2.status_code == 202

            await _wait_for_state(client, s1["id"], "IDLE")
            await _wait_for_state(client, s2["id"], "IDLE")

            # Plan mode uses plan_model_name when set, else model_name
            assert recorded_models["s1"] == ["deep-plan-model"]
            assert recorded_models["s2"] == ["alt-model"]

            # Context compression readiness test on SessionManager._build_openai_messages
            db: Database = app.state.db
            sm = app.state.session_manager
            m_old = await db.add_message(s1["id"], role="user", content="OLD_VERBOSE_MSG")
            await db.add_message(s1["id"], role="user", content="RECENT_MSG")
            await db.update_session_context_summary(
                s1["id"], "Summary of earlier work.", m_old.id
            )

            built = await sm._build_openai_messages(s1["id"], "plan")
            contents = [str(m.get("content", "")) for m in built]
            assert any("Summary of earlier work." in c for c in contents)
            assert not any("OLD_VERBOSE_MSG" in c for c in contents)
            assert any("RECENT_MSG" in c for c in contents)


async def test_max_agent_steps_resume_execute_and_per_session_limit(
    make_settings, target_repo: Path
) -> None:
    from app.llm_client import LLMResponse, LLMToolCall

    class _StepResumeFakeLLM:
        def __init__(self) -> None:
            self.exec_calls = 0

        async def complete(
            self,
            messages,
            tools,
            *,
            model=None,
            on_content_delta=None,
            on_reasoning_delta=None,
        ) -> LLMResponse:
            sys_prompt = str(messages[0].get("content", ""))
            is_plan = "PLAN MODE (read-only)" in sys_prompt
            if is_plan:
                has_plan_tool = any(
                    m.get("role") == "tool" and m.get("name") == "update_plan"
                    for m in messages
                )
                if not has_plan_tool:
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="tc-plan-1",
                                name="update_plan",
                                arguments='{"content":"# Plan\\n- [ ] Step 1"}',
                            )
                        ],
                    )
                return LLMResponse(content="Plan ready.", tool_calls=[])

            self.exec_calls += 1
            if self.exec_calls <= 3:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id=f"tc-exec-{self.exec_calls}",
                            name="list_files",
                            arguments='{"path":"."}',
                        )
                    ],
                )
            return LLMResponse(content="All tasks finished.", tool_calls=[])

    settings = make_settings(max_agent_steps=2)
    app = create_app(settings=settings, llm_client=_StepResumeFakeLLM())

    async with LifespanManager(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = (await client.get("/api/health")).json()
            assert health["default_max_agent_steps"] == 2

            sess = (await client.post("/api/sessions", json={"title": "Step limit"})).json()
            sid = sess["id"]

            # Plan -> WAITING_PLAN_APPROVAL
            assert (
                await client.post(
                    f"/api/sessions/{sid}/messages", json={"content": "Do many steps"}
                )
            ).status_code == 202
            await _wait_for_state(client, sid, "WAITING_PLAN_APPROVAL")

            # Approve -> Execute hits max_agent_steps=2 -> ERROR
            assert (await client.post(f"/api/sessions/{sid}/plan/approve")).status_code == 202
            detail_err = await _wait_for_state(client, sid, "ERROR")
            assert "Exceeded maximum agent steps (2)." in (detail_err["error_message"] or "")
            assert detail_err["last_active_mode"] == "execute"

            # Raise per-session max_agent_steps via PATCH /settings
            latest_ev_before = detail_err["latest_event_id"]
            patched = await client.patch(
                f"/api/sessions/{sid}/settings", json={"max_agent_steps": 5}
            )
            assert patched.status_code == 200
            assert patched.json()["max_agent_steps"] == 5

            events_after = await app.state.db.list_events_after(sid, latest_ev_before)
            assert any(
                e.type == "session_updated" and e.payload.get("max_agent_steps") == 5
                for e in events_after
            )

            # Resume auto -> executes directly without going back to Plan -> COMPLETED
            res_exec = await client.post(
                f"/api/sessions/{sid}/resume", json={"mode": "auto"}
            )
            assert res_exec.status_code == 202
            res_data = res_exec.json()
            assert res_data["mode"] == "execute"
            assert res_data["state"] == "EXECUTING"
            assert res_data["max_steps"] == 5

            done = await _wait_for_state(client, sid, "COMPLETED")
            assert done["error_message"] is None

            # Reset per-session max_agent_steps back to server default with 0
            reset = await client.patch(
                f"/api/sessions/{sid}/settings", json={"max_agent_steps": 0}
            )
            assert reset.status_code == 200
            assert reset.json()["max_agent_steps"] is None

            # Session without plan_markdown rejects mode="execute" with 409
            s2 = (await client.post("/api/sessions", json={"title": "No plan"})).json()
            s2_id = s2["id"]
            db: Database = app.state.db
            await db.update_session_state(s2_id, SessionState.ERROR, error_message="boom")
            r_no_plan = await client.post(
                f"/api/sessions/{s2_id}/resume", json={"mode": "execute"}
            )
            assert r_no_plan.status_code == 409

            # Dangling assistant tool_call after PLANNING ERROR is repaired on auto resume
            await db.add_message(s2_id, role="user", content="Investigate repo")
            await db.add_message(
                s2_id,
                role="assistant",
                content="",
                tool_calls=[
                    {
                        "id": "tc-dangling-1",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": "{}"},
                    }
                ],
            )
            await db.insert_event(
                s2_id,
                "state_changed",
                {"from_state": "PLANNING", "state": "ERROR", "error_message": "boom"},
            )
            res_plan = await client.post(
                f"/api/sessions/{s2_id}/resume", json={"mode": "auto"}
            )
            assert res_plan.status_code == 202
            assert res_plan.json()["mode"] == "plan"
            assert res_plan.json()["state"] == "PLANNING"

            # Wait until resumed plan finishes cleanly
            s2_done = await _wait_for_state(client, s2_id, "WAITING_PLAN_APPROVAL")
            assert any(
                m["role"] == "tool"
                and m["tool_call_id"] == "tc-dangling-1"
                and "Interrupted before tool completed" in m["content"]
                for m in s2_done["messages"]
            )

