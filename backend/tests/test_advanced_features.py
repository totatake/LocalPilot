"""Tests for dynamic model switching, context compression, Web Push, and STT proxy."""

from __future__ import annotations

import asyncio
import base64
import json
import socket
from pathlib import Path
from typing import Any

import httpx
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.agent.context_compressor import find_safe_compression_cutoff
from app.db import Database
from app.llm_client import DeltaCallback, LLMResponse, OpenAICompatibleLLMClient
from app.main import create_app
from app.models import MessageRecord
from app.push_service import PushNotificationService

from tests.conftest import FakeLLMClient, make_tool_call


def _msg(
    idx: int,
    role: str,
    content: str = "",
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
) -> MessageRecord:
    return MessageRecord(
        id=idx,
        session_id="sess-1",
        role=role,
        content=content,
        tool_calls=tool_calls,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        is_compressed=False,
        created_at="2026-12-30T00:00:00+00:00",
    )


async def _wait_for_state(client: AsyncClient, sid: str, target: str, timeout: float = 5.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        r = await client.get(f"/api/sessions/{sid}")
        assert r.status_code == 200
        data = r.json()
        if data["state"] == target:
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Session {sid} did not reach state '{target}' within {timeout}s")


class _CompressingFakeLLM:
    """Fake LLM that handles context compression calls separately from agent turns."""

    def __init__(self, turns: list[LLMResponse], summary_text: str | None = "- Summarized earlier history") -> None:
        self.turns = list(turns)
        self.summary_text = summary_text
        self.calls: list[dict[str, Any]] = []
        self.summary_calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        on_content_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        is_summary = not tools and messages and "context compressor" in str(messages[0].get("content", ""))
        if is_summary:
            self.summary_calls.append({"messages": messages, "model": model})
            if self.summary_text is None:
                raise RuntimeError("Simulated LLM summary failure")
            return LLMResponse(content=self.summary_text, reasoning="", tool_calls=[])

        self.calls.append({"messages": messages, "tools": tools, "model": model})
        if not self.turns:
            return LLMResponse(content="Done.", reasoning="", tool_calls=[])
        resp = self.turns.pop(0)
        if resp.reasoning and on_reasoning_delta:
            await on_reasoning_delta(resp.reasoning)
        if resp.content and on_content_delta:
            await on_content_delta(resp.content)
        return resp


def test_find_safe_compression_cutoff_never_splits_tool_groups() -> None:
    msgs = [
        _msg(1, "user", "Start"),
        _msg(
            2,
            "assistant",
            "Checking files",
            tool_calls=[
                {"id": "tc1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
                {"id": "tc2", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        ),
        _msg(3, "tool", "file1.py", tool_call_id="tc1", tool_name="list_files"),
        _msg(4, "tool", "print(1)", tool_call_id="tc2", tool_name="read_file"),
        _msg(5, "assistant", "Found issue"),
        _msg(6, "user", "Continue"),
        _msg(
            7,
            "assistant",
            "Searching",
            tool_calls=[
                {"id": "tc3", "type": "function", "function": {"name": "grep_search", "arguments": "{}"}},
                {"id": "tc4", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        ),
        _msg(8, "tool", "match1", tool_call_id="tc3", tool_name="grep_search"),
        _msg(9, "tool", "match2", tool_call_id="tc4", tool_name="read_file"),
        _msg(10, "assistant", "Latest response"),
    ]

    # keep_recent=2 would naively cut at index 8 (inside tc3/tc4 tool results) -> must step back to 6
    cut = find_safe_compression_cutoff(msgs, keep_recent=2)
    assert cut == 6
    assert msgs[cut].role == "assistant"
    assert not msgs[cut - 1].tool_calls

    # keep_recent=7 would naively cut at index 3 (inside tc1/tc2 tool results) -> must step back to 1
    cut2 = find_safe_compression_cutoff(msgs, keep_recent=7)
    assert cut2 == 1
    assert msgs[cut2].role == "assistant"


async def test_models_listing_strata_and_fallback(make_settings, monkeypatch) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]

    base_url = f"http://127.0.0.1:{unused_port}/v1"
    expected_models_url = f"{base_url}/models"
    settings = make_settings(
        llm_base_url=base_url,
        llm_model="qwen-fast-7b",
        llm_plan_model="qwen-think-32b",
        llm_available_models="qwen-coder-14b, qwen-fast-7b",
    )

    # 1. Mocked Strata /models response merged with configured models
    real_async_client = httpx.AsyncClient

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "data": [
                    {"id": "qwen-strata-live", "owned_by": "strata"},
                    {"id": "qwen-fast-7b", "owned_by": "strata"},
                ]
            }

    class _MockHTTPClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _MockHTTPClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResp:
            assert url == expected_models_url
            return _FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", _MockHTTPClient)
    llm_client = OpenAICompatibleLLMClient(settings)
    result = await llm_client.list_models()
    assert result["strata_reachable"] is True
    assert result["error"] is None
    ids = [m["id"] for m in result["models"]]
    assert ids == ["qwen-strata-live", "qwen-fast-7b", "qwen-think-32b", "qwen-coder-14b"]
    by_id = {m["id"]: m["source"] for m in result["models"]}
    assert by_id["qwen-strata-live"] == "strata"
    assert by_id["qwen-fast-7b"] == "strata"
    assert by_id["qwen-think-32b"] == "config"
    assert by_id["qwen-coder-14b"] == "config"

    # 2a. Empty-message httpx exception (e.g. ConnectTimeout("")) still produces a clear error
    class _TimeoutHTTPClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _TimeoutHTTPClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResp:
            raise httpx.ConnectTimeout("")

    monkeypatch.setattr(httpx, "AsyncClient", _TimeoutHTTPClient)
    app_timeout = create_app(settings=settings, llm_client=OpenAICompatibleLLMClient(settings))
    async with LifespanManager(app_timeout):
        async with AsyncClient(transport=ASGITransport(app=app_timeout), base_url="http://test") as client:
            r_to = await client.get("/api/models")
            assert r_to.status_code == 200
            body_to = r_to.json()
            assert body_to["strata_reachable"] is False
            assert body_to["error"]
            assert "ConnectTimeout" in body_to["error"]
            to_ids = [m["id"] for m in body_to["models"]]
            assert "qwen-fast-7b" in to_ids
            assert "qwen-think-32b" in to_ids
            assert "qwen-coder-14b" in to_ids

    # 2b. Real unreachable port via GET /api/models returns graceful fallback
    monkeypatch.setattr(httpx, "AsyncClient", real_async_client)
    app = create_app(settings=settings, llm_client=OpenAICompatibleLLMClient(settings))
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r = await client.get("/api/models")
            assert r.status_code == 200
            body = r.json()
            assert body["strata_reachable"] is False
            assert body["error"]
            assert body["default_model"] == "qwen-fast-7b"
            assert body["default_plan_model"] == "qwen-think-32b"
            fallback_ids = [m["id"] for m in body["models"]]
            assert "qwen-fast-7b" in fallback_ids
            assert "qwen-think-32b" in fallback_ids
            assert "qwen-coder-14b" in fallback_ids


async def test_dynamic_model_switching_plan_vs_execute(make_settings) -> None:
    settings = make_settings(
        llm_model="default-exec-model",
        llm_plan_model="default-plan-model",
    )
    fake_llm = FakeLLMClient(
        turns=[
            LLMResponse(
                content="Planning step",
                tool_calls=[
                    make_tool_call(
                        "tc_plan",
                        "update_plan",
                        {"content": "# Plan\n- [ ] Update app.py"},
                    )
                ],
            ),
            LLMResponse(content="Plan ready for approval."),
            LLMResponse(content="Execute complete."),
        ]
    )
    app = create_app(settings=settings, llm_client=fake_llm)
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post("/api/sessions", json={"title": "Model Switch Test"})
            assert created.status_code == 201
            sid = created.json()["id"]
            assert created.json()["model_name"] == "default-exec-model"
            assert created.json()["plan_model_name"] == "default-plan-model"

            # Override both models via PATCH /models
            patched = await client.patch(
                f"/api/sessions/{sid}/models",
                json={"model_name": "qwen-fast-7b", "plan_model_name": "qwen-think-32b"},
            )
            assert patched.status_code == 200
            assert patched.json()["model_name"] == "qwen-fast-7b"
            assert patched.json()["plan_model_name"] == "qwen-think-32b"

            # Verify session_updated event was persisted
            events = await app.state.db.list_events_after(sid, 0)
            model_events = [e for e in events if e.type == "session_updated" and e.payload.get("model_name") == "qwen-fast-7b"]
            assert len(model_events) == 1
            assert model_events[0].payload["plan_model_name"] == "qwen-think-32b"

            # Run Plan mode -> should use qwen-think-32b
            msg_resp = await client.post(f"/api/sessions/{sid}/messages", json={"content": "Make a plan"})
            assert msg_resp.status_code == 202
            await _wait_for_state(client, sid, "WAITING_PLAN_APPROVAL")
            assert len(fake_llm.calls) == 2
            assert all(call["model"] == "qwen-think-32b" for call in fake_llm.calls)

            # Approve plan -> Execute mode should use qwen-fast-7b
            app_resp = await client.post(f"/api/sessions/{sid}/plan/approve")
            assert app_resp.status_code == 202
            await _wait_for_state(client, sid, "COMPLETED")
            assert len(fake_llm.calls) == 3
            assert fake_llm.calls[2]["model"] == "qwen-fast-7b"

            # Clearing plan_model_name with empty string resets it to None
            cleared = await client.patch(
                f"/api/sessions/{sid}/models",
                json={"plan_model_name": ""},
            )
            assert cleared.status_code == 200
            assert cleared.json()["plan_model_name"] is None
            assert cleared.json()["model_name"] == "qwen-fast-7b"


async def test_auto_and_manual_context_compression(make_settings) -> None:
    settings = make_settings(
        context_compress_enabled=True,
        context_compress_min_messages=4,
        context_compress_char_threshold=120,
        context_compress_keep_recent=2,
    )
    fake_llm = _CompressingFakeLLM(
        turns=[
            LLMResponse(content="Finished turn 1. " + ("x" * 90)),
            LLMResponse(content="Finished turn 2. " + ("y" * 90)),
            LLMResponse(content="Finished turn 3."),
        ],
        summary_text="- Early turns discussed X and Y",
    )
    app = create_app(settings=settings, llm_client=fake_llm)
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/api/sessions", json={"title": "Compress Test"})).json()["id"]

            # Turn 1 (2 msgs) -> below min_messages=4
            assert (await client.post(f"/api/sessions/{sid}/messages", json={"content": "First " + ("a" * 80)})).status_code == 202
            await _wait_for_state(client, sid, "IDLE")
            assert len(fake_llm.summary_calls) == 0

            # Turn 2 (4 msgs, >120 chars) -> stays IDLE, no compression yet until next loop step
            assert (await client.post(f"/api/sessions/{sid}/messages", json={"content": "Second " + ("b" * 80)})).status_code == 202
            await _wait_for_state(client, sid, "IDLE")
            assert len(fake_llm.summary_calls) == 0

            # Turn 3 (5 msgs, >120 chars at start of loop) -> triggers auto compression!
            assert (await client.post(f"/api/sessions/{sid}/messages", json={"content": "Third request"})).status_code == 202
            await _wait_for_state(client, sid, "IDLE")

            assert len(fake_llm.summary_calls) == 1
            # Next agent LLM call should include injected context summary system message
            third_call_msgs = fake_llm.calls[-1]["messages"]
            sys_contents = [m["content"] for m in third_call_msgs if m["role"] == "system"]
            assert any("Early turns discussed X and Y" in c for c in sys_contents)

            # Verify SSE event and DB state
            events = await app.state.db.list_events_after(sid, 0)
            comp_events = [e for e in events if e.type == "context_compressed"]
            assert len(comp_events) == 1
            assert comp_events[0].payload["compressed_count"] >= 2

            stats = (await client.get(f"/api/sessions/{sid}/context")).json()
            assert stats["compressed_messages"] >= 2
            assert stats["has_summary"] is True
            assert "Early turns discussed X and Y" in stats["context_summary"]

            # Manual compression forces another pass cleanly
            manual = await client.post(f"/api/sessions/{sid}/compress")
            assert manual.status_code == 200
            assert manual.json()["compressed"] is True

            # Verify 409 Conflict when session is actively running
            gate = asyncio.Event()

            async def _blocked_task() -> None:
                await gate.wait()

            app.state.session_manager._spawn_task(sid, "plan", _blocked_task())
            try:
                conflict = await client.post(f"/api/sessions/{sid}/compress")
                assert conflict.status_code == 409
            finally:
                gate.set()
                await asyncio.sleep(0.05)


async def test_context_compression_extractive_fallback(make_settings) -> None:
    settings = make_settings(
        context_compress_enabled=True,
        context_compress_min_messages=4,
        context_compress_char_threshold=50,
        context_compress_keep_recent=2,
    )
    failing_llm = _CompressingFakeLLM(turns=[], summary_text=None)
    app = create_app(settings=settings, llm_client=failing_llm)
    async with LifespanManager(app):
        db: Database = app.state.db
        sess = await db.create_session(title="Fallback Test", model_name="fake-qwen")
        for i in range(4):
            await db.add_message(sess.id, role="user" if i % 2 == 0 else "assistant", content=f"Msg {i} details")
        res = await app.state.session_manager.compressor.compress(sess.id, force=True)
        assert res.compressed is True
        assert "Msg 0 details" in res.summary
        assert len(failing_llm.summary_calls) == 1


async def test_vapid_generation_reload_and_web_push_hooks(make_settings) -> None:
    settings = make_settings(push_enabled=True)
    sent_payloads: list[dict[str, Any]] = []
    fail_endpoints: dict[str, int] = {}

    class _HttpErr(Exception):
        def __init__(self, status_code: int) -> None:
            super().__init__(f"HTTP {status_code}")
            self.response = type("Resp", (), {"status_code": status_code})()

    def _fake_sender(
        sub_info: dict[str, Any],
        payload_str: str,
        private_key_path: str,
        vapid_claims: dict[str, str],
    ) -> None:
        ep = sub_info["endpoint"]
        if ep in fail_endpoints:
            raise _HttpErr(fail_endpoints[ep])
        assert Path(private_key_path).is_file()
        assert vapid_claims.get("sub") == settings.vapid_subject
        sent_payloads.append({"endpoint": ep, "payload": json.loads(payload_str)})

    fake_llm = FakeLLMClient(
        turns=[
            LLMResponse(
                content="Planning",
                tool_calls=[
                    make_tool_call("tc_plan", "update_plan", {"content": "# Plan\n- [ ] Edit"}),
                ],
            ),
            LLMResponse(content="Plan ready."),
            LLMResponse(
                content="Editing file",
                tool_calls=[
                    make_tool_call(
                        "tc_edit",
                        "edit_file",
                        {"path": "README.md", "old_str": "# Sample Repo", "new_str": "# Updated Repo"},
                    )
                ],
            ),
            LLMResponse(content="All done."),
        ]
    )

    app = create_app(settings=settings, llm_client=fake_llm, push_sender=_fake_sender)
    async with LifespanManager(app):
        # Verify VAPID EC P-256 uncompressed public key (65 bytes starting with 0x04)
        pub_key = app.state.push_service.vapid_public_key
        padded = pub_key + "=" * (-len(pub_key) % 4)
        raw_pub = base64.urlsafe_b64decode(padded)
        assert len(raw_pub) == 65
        assert raw_pub[0] == 0x04

        # Second PushNotificationService reloads identical VAPID key from disk
        reloaded = PushNotificationService(app.state.db, settings, sender=_fake_sender)
        reloaded.initialize()
        assert reloaded.vapid_public_key == pub_key

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            cfg = (await client.get("/api/push/config")).json()
            assert cfg["enabled"] is True
            assert cfg["vapid_public_key"] == pub_key
            assert cfg["subscription_count"] == 0

            # Subscribe valid endpoint + expired endpoint (returns 410)
            sub_ok = await client.post(
                "/api/push/subscribe",
                json={
                    "endpoint": "https://push.example/ok",
                    "keys": {"p256dh": "p256-ok", "auth": "auth-ok"},
                },
            )
            assert sub_ok.status_code == 201

            sub_gone = await client.post(
                "/api/push/subscribe",
                json={
                    "endpoint": "https://push.example/gone",
                    "keys": {"p256dh": "p256-gone", "auth": "auth-gone"},
                },
            )
            assert sub_gone.status_code == 201
            fail_endpoints["https://push.example/gone"] = 410

            # Test push removes 410 subscription automatically
            test_res = (await client.post("/api/push/test")).json()
            assert test_res == {"sent": 1, "failed": 0, "removed": 1}
            assert (await client.get("/api/push/config")).json()["subscription_count"] == 1
            assert sent_payloads[-1]["payload"]["title"] == "LocalPilot: テスト通知"

            # Trigger EventBus hooks through real session flow
            sent_payloads.clear()
            sid = (await client.post("/api/sessions", json={"title": "Push Flow"})).json()["id"]
            assert (await client.post(f"/api/sessions/{sid}/messages", json={"content": "Update README"})).status_code == 202
            await _wait_for_state(client, sid, "WAITING_PLAN_APPROVAL")
            assert any(p["payload"]["title"] == "LocalPilot: 計画承認待ち" for p in sent_payloads)

            # Approve plan -> tool approval push
            assert (await client.post(f"/api/sessions/{sid}/plan/approve")).status_code == 202
            await _wait_for_state(client, sid, "WAITING_TOOL_APPROVAL")
            assert any(
                p["payload"]["title"] == "LocalPilot: ツール承認待ち"
                and "README.md" in p["payload"]["body"]
                for p in sent_payloads
            )

            # Approve edit -> COMPLETED push
            approvals_resp = await client.get(f"/api/sessions/{sid}/approvals?status=PENDING")
            assert approvals_resp.status_code == 200
            approvals = approvals_resp.json()
            assert len(approvals) == 1
            dec = await client.post(
                f"/api/sessions/{sid}/approvals/{approvals[0]['id']}/decision",
                json={"decision": "approve"},
            )
            assert dec.status_code == 200
            await _wait_for_state(client, sid, "COMPLETED")
            assert any(p["payload"]["title"] == "LocalPilot: タスク完了" for p in sent_payloads)

            # Direct ERROR state event also pushes
            await app.state.event_bus.publish(
                sid,
                "state_changed",
                {"state": "ERROR", "error_message": "Simulated boom"},
            )
            assert any(
                p["payload"]["title"] == "LocalPilot: エラー発生"
                and "Simulated boom" in p["payload"]["body"]
                for p in sent_payloads
            )

            # Unsubscribe removes remaining endpoint
            unsub = (
                await client.post(
                    "/api/push/unsubscribe",
                    json={"endpoint": "https://push.example/ok"},
                )
            ).json()
            assert unsub["deleted"] is True
            assert (await client.get("/api/push/config")).json()["subscription_count"] == 0


async def test_audio_transcribe_503_and_health_flags(make_settings) -> None:
    settings = make_settings(stt_base_url="", push_enabled=True)
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            health = (await client.get("/api/health")).json()
            assert health["ok"] is True
            assert health["stt_available"] is False
            assert health["push_enabled"] is True

            r = await client.post(
                "/api/audio/transcribe",
                files={"file": ("clip.webm", b"fake-audio-bytes", "audio/webm")},
                data={"language": "ja-JP"},
            )
            assert r.status_code == 503
