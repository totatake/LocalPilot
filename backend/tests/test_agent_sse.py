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

            # SSE Last-Event-ID replay test (read directly from EventBus & verify via DB order)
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
                    data_line = [ln for ln in frame.splitlines() if ln.startswith("data: ")][0]
                    replayed.append(json.loads(data_line[6:]))
            await gen.aclose()

            assert len(replayed) > 0
            ids = [ev["id"] for ev in replayed]
            assert all(eid > mid_event_id for eid in ids)
            assert ids == sorted(ids)
            assert len(ids) == len(set(ids))
            event_types = {ev["event_type"] for ev in replayed}
            assert {"approval_requested", "approval_resolved", "checkpoint_created", "command_finished"} <= event_types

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
