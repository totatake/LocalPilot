"""Shared pytest fixtures: temporary Git repo, settings, and scripted FakeLLMClient."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.llm_client import DeltaCallback, LLMResponse, LLMToolCall


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def target_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")

    (repo / ".gitignore").write_text(".env\nnode_modules/\nignored.log\n", encoding="utf-8")
    (repo / "app.py").write_text(
        "def greet(name: str) -> str:\n"
        "    return f'Hello, {name}!'\n"
        "\n"
        "def duplicate():\n"
        "    return 1\n"
        "\n"
        "def duplicate_two():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "app.py", "README.md")
    _git(repo, "commit", "-m", "Initial commit")

    # Create ignored files that must NEVER be deleted by rollback or listed by list_files
    (repo / ".env").write_text("SECRET=keep-me\n", encoding="utf-8")
    (repo / "ignored.log").write_text("should be ignored\n", encoding="utf-8")
    nm = repo / "node_modules"
    nm.mkdir()
    (nm / "pkg.js").write_text("module.exports = {};\n", encoding="utf-8")

    return repo


@pytest.fixture
def make_settings(tmp_path: Path, target_repo: Path) -> Callable[..., Settings]:
    def _factory(**overrides: Any) -> Settings:
        data_dir = tmp_path / "lp_data"
        db_path = data_dir / "local_pilot.db"
        defaults = {
            "llm_base_url": "http://127.0.0.1:9999/v1",
            "llm_api_key": "test-key",
            "llm_model": "fake-qwen",
            "target_project_dir": str(target_repo),
            "database_path": str(db_path),
            "data_dir": str(data_dir),
            "frontend_dist_dir": str(tmp_path / "no_dist"),
            "command_timeout_sec": 10.0,
            "command_output_tail_lines": 5,
            "max_agent_steps": 15,
        }
        defaults.update(overrides)
        return Settings(**defaults)

    return _factory


class FakeLLMClient:
    """Scripted mock LLM supporting streaming content, reasoning, and tool calls."""

    def __init__(self, turns: list[LLMResponse]) -> None:
        self.turns = list(turns)
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        on_content_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        self.calls.append({"messages": messages, "tools": tools, "model": model})
        if not self.turns:
            return LLMResponse(content="Done.", reasoning="", tool_calls=[])
        resp = self.turns.pop(0)
        if resp.reasoning and on_reasoning_delta:
            await on_reasoning_delta(resp.reasoning)
        if resp.content and on_content_delta:
            await on_content_delta(resp.content)
        return resp


def make_tool_call(call_id: str, name: str, args: dict[str, Any]) -> LLMToolCall:
    import json

    return LLMToolCall(id=call_id, name=name, arguments=json.dumps(args, ensure_ascii=False))
