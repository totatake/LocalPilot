"""Multi-session background task manager with per-session project/model config and approval gates."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.agent.context_compressor import ContextCompressor
from app.agent.prompts import PLAN_SYSTEM_PROMPT, build_execute_system_prompt
from app.agent.state_machine import assert_transition
from app.config import Settings
from app.db import Database
from app.event_bus import DeltaBatcher, EventBus
from app.git_checkpoint import GitCheckpointError, create_checkpoint, is_git_repo
from app.llm_client import LLMClientProtocol, LLMToolCall
from app.models import (
    ApprovalRecord,
    ApprovalStatus,
    MessageRecord,
    SessionDetail,
    SessionState,
)
from app.preview_detector import PreviewProcessManager
from app.tools import PLAN_MODE_TOOL_NAMES, get_tools_for_mode
from app.tools.command import execute_command, prepare_command
from app.tools.edit import apply_edit, prepare_edit
from app.tools.files import grep_search, list_files, read_file
from app.tools.plan import update_plan

logger = logging.getLogger(__name__)


class ConflictError(RuntimeError):
    """Raised when an action conflicts with the current session state."""


class NotFoundError(LookupError):
    """Raised when a session or approval does not exist."""


@dataclass
class SessionRuntime:
    """In-memory runtime state for a single session (isolated for parallel execution)."""

    session_id: str
    task: asyncio.Task[None] | None = None
    approval_waiters: dict[str, asyncio.Event] = field(default_factory=dict)
    active_mode: Literal["plan", "execute"] | None = None

    @property
    def is_running(self) -> bool:
        return self.task is not None and not self.task.done()

    @property
    def is_idle_runtime(self) -> bool:
        return not self.is_running and not self.approval_waiters


class SessionManager:
    """Manages detached asyncio.Task agent loops keyed by session_id for parallel execution."""

    def __init__(
        self,
        db: Database,
        event_bus: EventBus,
        settings: Settings,
        llm_client: LLMClientProtocol,
        preview_manager: PreviewProcessManager | None = None,
    ) -> None:
        self.db = db
        self.event_bus = event_bus
        self.settings = settings
        self.llm_client = llm_client
        self.preview_manager = preview_manager or PreviewProcessManager()
        self.compressor = ContextCompressor(db, event_bus, settings, llm_client)
        self._sessions: dict[str, SessionRuntime] = {}
        self._project_git_locks: dict[str, asyncio.Lock] = {}

    def get_project_lock(self, project_path: Path) -> asyncio.Lock:
        key = str(project_path.expanduser().resolve())
        lock = self._project_git_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._project_git_locks[key] = lock
        return lock

    def _get_or_create_runtime(self, session_id: str) -> SessionRuntime:
        runtime = self._sessions.get(session_id)
        if runtime is None:
            runtime = SessionRuntime(session_id=session_id)
            self._sessions[session_id] = runtime
        return runtime

    def _cleanup_runtime(self, session_id: str) -> None:
        runtime = self._sessions.get(session_id)
        if runtime is not None and runtime.is_idle_runtime:
            self._sessions.pop(session_id, None)

    def get_runtime(self, session_id: str) -> SessionRuntime | None:
        return self._sessions.get(session_id)

    def list_active_session_ids(self) -> list[str]:
        return [sid for sid, rt in self._sessions.items() if rt.is_running]

    def _session_project_path(self, session: SessionDetail) -> Path:
        if session.project_path.strip():
            return Path(session.project_path).expanduser().resolve()
        return self.settings.target_project_path

    def _session_model(
        self, session: SessionDetail, mode: Literal["plan", "execute"]
    ) -> str:
        if mode == "plan":
            return (
                (session.plan_model_name or "").strip()
                or session.model_name.strip()
                or self.settings.llm_model
            )
        return session.model_name.strip() or self.settings.llm_model

    async def recover_on_startup(self) -> None:
        """Recover sessions and background commands left mid-flight when the server previously stopped."""
        await self.db.recover_interrupted_commands()
        interrupted_ids = await self.db.recover_interrupted_sessions()
        for sid in interrupted_ids:
            await self.event_bus.publish(
                sid,
                "state_changed",
                {
                    "state": SessionState.ERROR.value,
                    "error_message": "Server restarted while agent task was running.",
                },
            )
            await self.event_bus.publish(
                sid,
                "error",
                {"message": "Server restarted while agent task was running."},
            )

    async def shutdown(self) -> None:
        """Cancel all running background tasks and dev servers cleanly on server shutdown."""
        tasks = [rt.task for rt in self._sessions.values() if rt.task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._sessions.clear()
        await self.preview_manager.stop_all()

    async def _transition(
        self,
        session_id: str,
        target: SessionState,
        error_message: str | None = None,
        *,
        strict: bool = True,
    ) -> None:
        session = await self.db.get_session(session_id)
        if session is None:
            return
        if strict and session.state != target:
            assert_transition(session.state, target)
        await self.db.update_session_state(session_id, target, error_message=error_message)
        await self.event_bus.publish(
            session_id,
            "state_changed",
            {
                "from_state": session.state.value,
                "state": target.value,
                "error_message": error_message,
            },
        )

    def is_running(self, session_id: str) -> bool:
        runtime = self._sessions.get(session_id)
        return runtime is not None and runtime.is_running

    def _spawn_task(
        self,
        session_id: str,
        mode: Literal["plan", "execute"],
        coro: Any,
    ) -> None:
        runtime = self._get_or_create_runtime(session_id)
        if runtime.is_running:
            raise ConflictError("Agent task is already running for this session.")

        runtime.active_mode = mode

        async def _wrapper() -> None:
            try:
                await coro
            finally:
                rt = self._sessions.get(session_id)
                if rt is not None and rt.task is asyncio.current_task():
                    rt.task = None
                    rt.active_mode = None
                    self._cleanup_runtime(session_id)

        runtime.task = asyncio.create_task(_wrapper(), name=f"localpilot-{session_id[:8]}")

    async def submit_user_message(self, session_id: str, content: str) -> MessageRecord:
        session = await self.db.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session not found: {session_id}")

        allowed_states = {
            SessionState.IDLE,
            SessionState.WAITING_PLAN_APPROVAL,
            SessionState.COMPLETED,
            SessionState.ERROR,
        }
        if session.state not in allowed_states or self.is_running(session_id):
            raise ConflictError(
                f"Cannot send message while session is in state '{session.state.value}'."
            )

        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Message content cannot be empty.")

        if session.title == "New Session":
            short_title = cleaned.splitlines()[0][:60].strip() or "New Session"
            await self.db.update_session_title(session_id, short_title)
            await self.event_bus.publish(
                session_id, "session_updated", {"title": short_title}
            )

        msg = await self.db.add_message(session_id, role="user", content=cleaned)
        await self.event_bus.publish(
            session_id, "message_created", {"message": msg.model_dump()}
        )

        await self._transition(session_id, SessionState.PLANNING)
        self._spawn_task(session_id, "plan", self._run_agent_loop(session_id, mode="plan"))
        return msg

    async def approve_plan(self, session_id: str) -> None:
        session = await self.db.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session not found: {session_id}")

        if session.state != SessionState.WAITING_PLAN_APPROVAL:
            raise ConflictError(
                f"Plan can only be approved in WAITING_PLAN_APPROVAL (current: {session.state.value})."
            )
        if not session.plan_markdown.strip():
            raise ConflictError("Cannot approve an empty implementation plan.")

        msg = await self.db.add_message(
            session_id,
            role="user",
            content="Plan approved. Proceed with Execute mode according to implementation_plan.md.",
        )
        await self.event_bus.publish(
            session_id, "message_created", {"message": msg.model_dump()}
        )

        await self._transition(session_id, SessionState.EXECUTING)
        self._spawn_task(
            session_id, "execute", self._run_agent_loop(session_id, mode="execute")
        )

    def _session_max_steps(self, session: SessionDetail) -> int:
        if session.max_agent_steps is not None and session.max_agent_steps > 0:
            return session.max_agent_steps
        return max(1, self.settings.max_agent_steps)

    async def resume_session(
        self,
        session_id: str,
        *,
        mode: Literal["auto", "execute", "plan"] = "auto",
        max_steps: int | None = None,
        prompt: str | None = None,
    ) -> dict[str, Any]:
        session = await self.db.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session not found: {session_id}")

        if session.state != SessionState.ERROR or self.is_running(session_id):
            raise ConflictError(
                f"Session can only be resumed from ERROR state (current: {session.state.value})."
            )

        target_mode: Literal["plan", "execute"]
        if mode == "auto":
            target_mode = (
                "execute"
                if (session.last_active_mode == "execute" and bool(session.plan_markdown.strip()))
                else "plan"
            )
        elif mode == "execute":
            if not session.plan_markdown.strip():
                raise ConflictError(
                    "Cannot resume in Execute mode without an implementation plan."
                )
            target_mode = "execute"
        else:
            target_mode = "plan"

        # Repair dangling assistant tool_calls after the last user message so OpenAI API stays valid
        for m in reversed(session.messages):
            if m.role == "user":
                break
            if m.role == "assistant" and m.tool_calls:
                for tc in m.tool_calls:
                    tc_id = str(tc.get("id", "")).strip()
                    if tc_id and not await self.db.has_tool_result(session_id, tc_id):
                        fn = tc.get("function") or {}
                        fn_name = str(fn.get("name", "tool"))
                        await self._emit_tool_result(
                            session_id,
                            tc_id,
                            fn_name,
                            "Interrupted before tool completed; resuming session.",
                        )

        cleaned_prompt = (prompt or "").strip()
        if not cleaned_prompt:
            cleaned_prompt = (
                "Continue executing the remaining tasks in implementation_plan.md from where you left off."
                if target_mode == "execute"
                else "Continue investigating and updating implementation_plan.md from where you left off."
            )

        msg = await self.db.add_message(session_id, role="user", content=cleaned_prompt)
        await self.event_bus.publish(
            session_id, "message_created", {"message": msg.model_dump()}
        )

        next_state = (
            SessionState.EXECUTING if target_mode == "execute" else SessionState.PLANNING
        )
        await self._transition(session_id, next_state, error_message=None)

        effective_steps = (
            max_steps if (max_steps is not None and max_steps > 0) else self._session_max_steps(session)
        )
        self._spawn_task(
            session_id,
            target_mode,
            self._run_agent_loop(session_id, mode=target_mode, max_steps=max_steps),
        )
        return {
            "accepted": True,
            "mode": target_mode,
            "state": next_state.value,
            "max_steps": effective_steps,
        }

    async def decide_approval(
        self,
        session_id: str,
        approval_id: str,
        decision: Literal["approve", "reject"],
        reason: str | None = None,
    ) -> ApprovalRecord:
        session = await self.db.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session not found: {session_id}")

        approval = await self.db.get_approval(approval_id)
        if approval is None or approval.session_id != session_id:
            raise NotFoundError(f"Approval not found: {approval_id}")

        if session.state != SessionState.WAITING_TOOL_APPROVAL:
            raise ConflictError(
                f"Session is not waiting for tool approval (current: {session.state.value})."
            )
        if approval.status != ApprovalStatus.PENDING:
            raise ConflictError(
                f"Approval is already resolved with status '{approval.status.value}'."
            )

        new_status = ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
        clean_reason = (reason or "").strip() or None
        updated = await self.db.resolve_approval(
            approval_id, new_status, rejection_reason=clean_reason
        )
        assert updated is not None

        await self.event_bus.publish(
            session_id,
            "approval_resolved",
            {
                "approval": updated.model_dump(),
            },
        )

        runtime = self._sessions.get(session_id)
        waiter = runtime.approval_waiters.get(approval_id) if runtime else None
        if waiter is not None:
            waiter.set()
        else:
            # Post-restart resume: execute/reject this resolved approval then continue Execute loop
            await self._transition(session_id, SessionState.EXECUTING)
            self._spawn_task(
                session_id,
                "execute",
                self._resume_after_restart(session_id, updated),
            )

        return updated

    async def cancel_session(self, session_id: str) -> SessionState:
        session = await self.db.get_session(session_id)
        if session is None:
            raise NotFoundError(f"Session not found: {session_id}")

        prev_state = session.state
        has_plan = bool(session.plan_markdown.strip())

        runtime = self._sessions.get(session_id)
        task = runtime.task if runtime else None
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

        cancelled_ids = await self.db.cancel_pending_approvals(session_id)
        for aid in cancelled_ids:
            if runtime is not None:
                waiter = runtime.approval_waiters.pop(aid, None)
                if waiter is not None:
                    waiter.set()
            rec = await self.db.get_approval(aid)
            if rec is not None:
                await self.event_bus.publish(
                    session_id, "approval_resolved", {"approval": rec.model_dump()}
                )

        self._cleanup_runtime(session_id)

        if prev_state == SessionState.PLANNING and has_plan:
            target = SessionState.WAITING_PLAN_APPROVAL
        else:
            target = SessionState.IDLE

        current = await self.db.get_session(session_id)
        if current is not None and current.state != target:
            await self._transition(session_id, target, error_message=None, strict=False)
        return target

    async def _build_openai_messages(
        self, session_id: str, mode: Literal["plan", "execute"]
    ) -> list[dict[str, Any]]:
        session = await self.db.get_session(session_id)
        assert session is not None
        sys_prompt = (
            PLAN_SYSTEM_PROMPT
            if mode == "plan"
            else build_execute_system_prompt(session.plan_markdown)
        )
        openai_msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]

        # Context compression: inject summary and omit compressed history
        if session.context_summary.strip():
            openai_msgs.append(
                {
                    "role": "system",
                    "content": (
                        "Summary of earlier conversation and tool results "
                        "(compressed to save context window):\n"
                        f"{session.context_summary.strip()}"
                    ),
                }
            )

        for m in session.messages:
            if m.is_compressed:
                continue
            if m.role == "user":
                openai_msgs.append({"role": "user", "content": m.content})
            elif m.role == "assistant":
                item: dict[str, Any] = {"role": "assistant", "content": m.content or ""}
                if m.tool_calls:
                    item["tool_calls"] = m.tool_calls
                openai_msgs.append(item)
            elif m.role == "tool":
                openai_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": m.tool_call_id or "",
                        "name": m.tool_name or "tool",
                        "content": m.content,
                    }
                )
        return openai_msgs

    async def _emit_tool_result(
        self, session_id: str, tool_call_id: str, tool_name: str, result_text: str
    ) -> None:
        msg = await self.db.add_message(
            session_id,
            role="tool",
            content=result_text,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
        )
        await self.event_bus.publish(
            session_id,
            "tool_call_result",
            {
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "result": result_text,
                "message_id": msg.id,
            },
        )

    async def _create_checkpoint_if_git(
        self, session_id: str, approval_id: str, target_root: Path, rel_path: str
    ) -> str | None:
        if not await is_git_repo(target_root):
            return None
        checkpoint_id = str(uuid.uuid4())
        reason = f"LocalPilot auto-checkpoint before editing {rel_path}"
        info = await create_checkpoint(target_root, checkpoint_id, reason)
        rec = await self.db.create_checkpoint(
            session_id=session_id,
            approval_id=approval_id,
            git_ref=info["git_ref"],
            commit_sha=info["commit_sha"],
            tree_sha=info["tree_sha"],
            reason=reason,
            checkpoint_id=checkpoint_id,
        )
        await self.db.set_approval_checkpoint(approval_id, rec.id)
        await self.event_bus.publish(
            session_id,
            "checkpoint_created",
            {"checkpoint": rec.model_dump()},
        )
        return rec.id

    async def _execute_approved_edit(
        self, session_id: str, target_root: Path, approval: ApprovalRecord
    ) -> str:
        async with self.get_project_lock(target_root):
            args = approval.arguments
            proposal, err = prepare_edit(
                target_root,
                path=str(args.get("path", "")),
                old_str=str(args.get("old_str", "")),
                new_str=str(args.get("new_str", "")),
                create_if_missing=bool(args.get("create_if_missing", False)),
            )
            if err or proposal is None:
                return err or "Edit failed validation before applying."

            checkpoint_note = ""
            try:
                cp_id = await self._create_checkpoint_if_git(
                    session_id, approval.id, target_root, proposal.rel_path
                )
                if cp_id:
                    checkpoint_note = f" (checkpoint: {cp_id[:8]})"
            except GitCheckpointError as exc:
                checkpoint_note = f" (warning: checkpoint skipped - {exc})"

            ok, summary = apply_edit(target_root, proposal)
            if not ok:
                return summary
            return summary + checkpoint_note

    async def _execute_approved_command(
        self, session_id: str, target_root: Path, approval: ApprovalRecord
    ) -> str:
        args = approval.arguments
        preview, err = prepare_command(
            target_root,
            command=str(args.get("command", "")),
            workdir=str(args.get("workdir", ".")),
            timeout_sec=args.get("timeout_sec"),
            default_timeout_sec=self.settings.command_timeout_sec,
            background=bool(args.get("background", False)),
        )
        if err or preview is None:
            return err or "Command failed validation before execution."

        llm_result, _ = await execute_command(
            db=self.db,
            event_bus=self.event_bus,
            session_id=session_id,
            approval_id=approval.id,
            preview=preview,
            tail_lines=self.settings.effective_command_tail_lines,
            preview_manager=self.preview_manager,
            tailscale_host=self.settings.tailscale_host,
            preview_scheme=self.settings.preview_scheme,
            startup_wait_sec=self.settings.background_startup_wait_sec,
        )
        return llm_result

    async def _wait_for_approval(
        self,
        session_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        preview: dict[str, Any],
    ) -> ApprovalRecord:
        session = await self.db.get_session(session_id)
        prev_state = session.state if session else SessionState.EXECUTING
        if session is not None and session.state != SessionState.WAITING_TOOL_APPROVAL:
            assert_transition(session.state, SessionState.WAITING_TOOL_APPROVAL)

        waiter = asyncio.Event()
        approval = await self.db.create_approval(
            session_id=session_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            preview=preview,
            transition_to_waiting=True,
        )
        runtime = self._get_or_create_runtime(session_id)
        runtime.approval_waiters[approval.id] = waiter

        await self.event_bus.publish(
            session_id,
            "state_changed",
            {
                "from_state": prev_state.value,
                "state": SessionState.WAITING_TOOL_APPROVAL.value,
                "error_message": None,
            },
        )
        await self.event_bus.publish(
            session_id,
            "approval_requested",
            {"approval": approval.model_dump()},
        )

        try:
            await waiter.wait()
        finally:
            rt = self._sessions.get(session_id)
            if rt is not None:
                rt.approval_waiters.pop(approval.id, None)
                self._cleanup_runtime(session_id)

        resolved = await self.db.get_approval(approval.id)
        if resolved is None:
            raise RuntimeError("Approval record disappeared while waiting.")
        return resolved

    def _format_rejection(self, tool_name: str, reason: str | None) -> str:
        if reason:
            return (
                f"User rejected {tool_name}. Reason: {reason}. "
                "Adjust your approach accordingly before retrying."
            )
        return f"User rejected {tool_name}. Do not retry the exact same action; ask or adjust."

    async def _handle_resolved_approval(
        self, session_id: str, target_root: Path, resolved: ApprovalRecord
    ) -> None:
        if resolved.status == ApprovalStatus.APPROVED:
            if resolved.tool_name == "edit_file":
                result_text = await self._execute_approved_edit(
                    session_id, target_root, resolved
                )
            elif resolved.tool_name == "run_command":
                result_text = await self._execute_approved_command(
                    session_id, target_root, resolved
                )
            else:
                result_text = f"Error: Unsupported approval tool '{resolved.tool_name}'."
        elif resolved.status == ApprovalStatus.REJECTED:
            result_text = self._format_rejection(resolved.tool_name, resolved.rejection_reason)
        else:
            result_text = f"Tool '{resolved.tool_name}' approval was cancelled."

        await self._emit_tool_result(
            session_id, resolved.tool_call_id, resolved.tool_name, result_text
        )

    async def _resume_after_restart(
        self, session_id: str, resolved: ApprovalRecord
    ) -> None:
        try:
            session = await self.db.get_session(session_id)
            if session is None:
                return
            target_root = self._session_project_path(session)

            await self._handle_resolved_approval(session_id, target_root, resolved)

            # Finish any remaining unexecuted tool_calls from the last assistant message
            session = await self.db.get_session(session_id)
            if session is None:
                return
            last_assistant = next(
                (m for m in reversed(session.messages) if m.role == "assistant" and m.tool_calls),
                None,
            )
            if last_assistant and last_assistant.tool_calls:
                pending_tcs: list[LLMToolCall] = []
                for tc in last_assistant.tool_calls:
                    tc_id = tc.get("id", "")
                    if tc_id and not await self.db.has_tool_result(session_id, tc_id):
                        fn = tc.get("function") or {}
                        pending_tcs.append(
                            LLMToolCall(
                                id=tc_id,
                                name=fn.get("name", ""),
                                arguments=fn.get("arguments", "{}"),
                            )
                        )
                if pending_tcs:
                    await self._process_tool_calls(session_id, "execute", pending_tcs)

            await self._run_agent_loop(session_id, mode="execute")
        except asyncio.CancelledError:
            logger.info("Session %s resume task cancelled", session_id)
            raise
        except Exception as exc:
            logger.exception("Error resuming session %s", session_id)
            err_msg = str(exc).strip() or type(exc).__name__
            await self._transition(
                session_id, SessionState.ERROR, error_message=err_msg, strict=False
            )
            await self.event_bus.publish(session_id, "error", {"message": err_msg})

    async def _process_tool_calls(
        self,
        session_id: str,
        mode: Literal["plan", "execute"],
        tool_calls: list[LLMToolCall],
    ) -> None:
        session = await self.db.get_session(session_id)
        if session is None:
            return
        target_root = self._session_project_path(session)

        for tc in tool_calls:
            if await self.db.has_tool_result(session_id, tc.id):
                continue

            try:
                args = json.loads(tc.arguments) if tc.arguments.strip() else {}
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be a JSON object.")
            except (json.JSONDecodeError, ValueError) as exc:
                await self.event_bus.publish(
                    session_id,
                    "tool_call_started",
                    {"tool_call_id": tc.id, "tool_name": tc.name, "arguments": {}},
                )
                await self._emit_tool_result(
                    session_id,
                    tc.id,
                    tc.name,
                    f"Error: Invalid JSON arguments for '{tc.name}': {exc}. Retry with valid JSON.",
                )
                continue

            await self.event_bus.publish(
                session_id,
                "tool_call_started",
                {"tool_call_id": tc.id, "tool_name": tc.name, "arguments": args},
            )

            # Server-side mode enforcement (defense in depth)
            if mode == "plan" and tc.name not in PLAN_MODE_TOOL_NAMES:
                await self._emit_tool_result(
                    session_id,
                    tc.id,
                    tc.name,
                    f"Error: Tool '{tc.name}' is NOT allowed in PLAN MODE (read-only). "
                    "Use list_files, grep_search, read_file, or update_plan instead.",
                )
                continue

            sc = self.settings.context_scale
            if tc.name == "list_files":
                result_text = list_files(
                    target_root,
                    path=str(args.get("path", ".")),
                    max_depth=int(args.get("max_depth", 4)),
                    limit=int(args.get("limit", 200 * sc)),
                )
                await self._emit_tool_result(session_id, tc.id, tc.name, result_text)

            elif tc.name == "grep_search":
                result_text = await grep_search(
                    target_root,
                    pattern=str(args.get("pattern", "")),
                    path=str(args.get("path", ".")),
                    glob=args.get("glob"),
                    case_sensitive=bool(args.get("case_sensitive", True)),
                    max_results=int(args.get("max_results", 100 * sc)),
                )
                await self._emit_tool_result(session_id, tc.id, tc.name, result_text)

            elif tc.name == "read_file":
                result_text = read_file(
                    target_root,
                    path=str(args.get("path", "")),
                    start_line=int(args.get("start_line", 1)),
                    end_line=int(args.get("end_line", 200 * sc)),
                    max_lines=500 * sc,
                )
                await self._emit_tool_result(session_id, tc.id, tc.name, result_text)

            elif tc.name == "update_plan":
                result_text = await update_plan(
                    self.db,
                    self.event_bus,
                    self.settings.data_dir_path,
                    session_id,
                    content=str(args.get("content", "")),
                )
                await self._emit_tool_result(session_id, tc.id, tc.name, result_text)

            elif tc.name == "edit_file":
                proposal, err = prepare_edit(
                    target_root,
                    path=str(args.get("path", "")),
                    old_str=str(args.get("old_str", "")),
                    new_str=str(args.get("new_str", "")),
                    create_if_missing=bool(args.get("create_if_missing", False)),
                )
                if err or proposal is None:
                    # Do NOT prompt user on mismatch/invalid path; return corrective message to LLM
                    await self._emit_tool_result(
                        session_id, tc.id, tc.name, err or "Error preparing edit."
                    )
                    continue

                preview = {
                    "path": proposal.rel_path,
                    "is_new_file": proposal.is_new_file,
                    "diff": proposal.diff,
                    "additions": proposal.additions,
                    "deletions": proposal.deletions,
                }
                resolved = await self._wait_for_approval(
                    session_id, tc.id, tc.name, args, preview
                )
                if resolved.status == ApprovalStatus.CANCELLED:
                    raise asyncio.CancelledError()
                await self._transition(session_id, SessionState.EXECUTING)
                await self._handle_resolved_approval(session_id, target_root, resolved)

            elif tc.name == "run_command":
                preview, err = prepare_command(
                    target_root,
                    command=str(args.get("command", "")),
                    workdir=str(args.get("workdir", ".")),
                    timeout_sec=args.get("timeout_sec"),
                    default_timeout_sec=self.settings.command_timeout_sec,
                    background=bool(args.get("background", False)),
                )
                if err or preview is None:
                    await self._emit_tool_result(
                        session_id, tc.id, tc.name, err or "Error preparing command."
                    )
                    continue

                ui_preview = {
                    "command": preview["command"],
                    "workdir": preview["workdir"],
                    "timeout_sec": preview["timeout_sec"],
                    "warnings": preview["warnings"],
                    "background": preview["background"],
                }
                resolved = await self._wait_for_approval(
                    session_id, tc.id, tc.name, args, ui_preview
                )
                if resolved.status == ApprovalStatus.CANCELLED:
                    raise asyncio.CancelledError()
                await self._transition(session_id, SessionState.EXECUTING)
                await self._handle_resolved_approval(session_id, target_root, resolved)

            else:
                await self._emit_tool_result(
                    session_id,
                    tc.id,
                    tc.name,
                    f"Error: Unknown tool '{tc.name}'.",
                )

    async def _run_agent_loop(
        self,
        session_id: str,
        mode: Literal["plan", "execute"],
        max_steps: int | None = None,
    ) -> None:
        tools = get_tools_for_mode(mode)
        try:
            step = 0
            last_limit = max(1, self.settings.max_agent_steps)
            while True:
                session = await self.db.get_session(session_id)
                if session is None:
                    return
                last_limit = (
                    max_steps
                    if (max_steps is not None and max_steps > 0)
                    else self._session_max_steps(session)
                )
                if step >= last_limit:
                    break
                step += 1
                model_name = self._session_model(session, mode)
                try:
                    await self.compressor.compress(
                        session_id, model_name=model_name, force=False
                    )
                except Exception:
                    logger.exception("Auto context compression failed for session %s", session_id)
                openai_messages = await self._build_openai_messages(session_id, mode)
                stream_id = str(uuid.uuid4())
                content_batcher = DeltaBatcher(
                    self.event_bus,
                    session_id,
                    "token_delta",
                    extra_payload={"stream_id": stream_id},
                )
                reasoning_batcher = DeltaBatcher(
                    self.event_bus,
                    session_id,
                    "reasoning_delta",
                    extra_payload={"stream_id": stream_id},
                )

                response = await self.llm_client.complete(
                    openai_messages,
                    tools,
                    model=model_name,
                    on_content_delta=content_batcher.add,
                    on_reasoning_delta=reasoning_batcher.add,
                )
                await reasoning_batcher.flush()
                await content_batcher.flush()

                serialized_tcs = (
                    [tc.to_openai_dict() for tc in response.tool_calls]
                    if response.tool_calls
                    else None
                )
                assistant_msg = await self.db.add_message(
                    session_id,
                    role="assistant",
                    content=response.content,
                    reasoning=response.reasoning,
                    tool_calls=serialized_tcs,
                )
                await self.event_bus.publish(
                    session_id,
                    "message_created",
                    {"message": assistant_msg.model_dump(), "stream_id": stream_id},
                )

                if not response.tool_calls:
                    session = await self.db.get_session(session_id)
                    if mode == "plan":
                        if session and session.plan_markdown.strip():
                            await self._transition(session_id, SessionState.WAITING_PLAN_APPROVAL)
                        else:
                            await self._transition(session_id, SessionState.IDLE)
                    else:
                        await self._transition(session_id, SessionState.COMPLETED)
                    return

                await self._process_tool_calls(session_id, mode, response.tool_calls)

            raise RuntimeError(
                f"Exceeded maximum agent steps ({last_limit})."
            )

        except asyncio.CancelledError:
            logger.info("Agent loop cancelled for session %s", session_id)
            raise
        except Exception as exc:
            logger.exception("Agent loop error for session %s", session_id)
            err_msg = str(exc).strip() or type(exc).__name__
            await self._transition(
                session_id, SessionState.ERROR, error_message=err_msg, strict=False
            )
            await self.event_bus.publish(session_id, "error", {"message": err_msg})
