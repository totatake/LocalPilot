"""OpenAI-compatible streaming LLM client with reasoning_content and <think> tag extraction."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

import httpx

from app.config import Settings

OPEN_THINK = "<think>"
CLOSE_THINK = "</think>"


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: str

    def to_openai_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.arguments,
            },
        }


@dataclass
class LLMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)


DeltaCallback = Callable[[str], Awaitable[None]]


class LLMClientProtocol(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        on_content_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse: ...


class _ThinkTagSplitter:
    """Splits inline <think>...</think> tags from streaming content chunks."""

    def __init__(self) -> None:
        self._in_think = False
        self._buffer = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        """Return list of (kind, chunk) where kind is 'content' or 'reasoning'."""
        if not text:
            return []
        self._buffer += text
        out: list[tuple[str, str]] = []

        while self._buffer:
            tag = CLOSE_THINK if self._in_think else OPEN_THINK
            kind = "reasoning" if self._in_think else "content"

            idx = self._buffer.find(tag)
            if idx != -1:
                if idx > 0:
                    out.append((kind, self._buffer[:idx]))
                self._buffer = self._buffer[idx + len(tag) :]
                self._in_think = not self._in_think
                continue

            # Hold back any suffix that could be a partial prefix of tag
            keep = 0
            max_prefix = min(len(tag) - 1, len(self._buffer))
            for k in range(max_prefix, 0, -1):
                if self._buffer.endswith(tag[:k]):
                    keep = k
                    break

            emit_len = len(self._buffer) - keep
            if emit_len > 0:
                out.append((kind, self._buffer[:emit_len]))
                self._buffer = self._buffer[emit_len:]
            break

        return out

    def flush(self) -> list[tuple[str, str]]:
        if not self._buffer:
            return []
        kind = "reasoning" if self._in_think else "content"
        chunk = self._buffer
        self._buffer = ""
        return [(kind, chunk)]


def _extract_nonstream_think(content: str, reasoning: str) -> tuple[str, str]:
    if not content:
        return "", reasoning
    splitter = _ThinkTagSplitter()
    content_parts: list[str] = []
    reasoning_parts: list[str] = [reasoning] if reasoning else []
    for kind, chunk in splitter.feed(content) + splitter.flush():
        if kind == "reasoning":
            reasoning_parts.append(chunk)
        else:
            content_parts.append(chunk)
    return "".join(content_parts), "".join(reasoning_parts)


class OpenAICompatibleLLMClient:
    """Async client for OpenAI-compatible endpoints (Strata / vLLM / llama.cpp / Qwen)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _endpoint(self) -> str:
        base = self.settings.llm_base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _models_endpoint(self) -> str:
        base = self.settings.llm_base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        return f"{base}/models"

    async def list_models(self) -> dict[str, Any]:
        """Query Strata/OpenAI-compatible /models and merge configured fallback models."""
        merged: dict[str, dict[str, str]] = {}
        strata_reachable = False
        error: str | None = None

        headers = {"Authorization": f"Bearer {self.settings.llm_api_key}"}
        timeout = httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(self._models_endpoint(), headers=headers)
                resp.raise_for_status()
                data = resp.json()
                raw_items = data.get("data") if isinstance(data, dict) else None
                if isinstance(raw_items, list):
                    strata_reachable = True
                    for item in raw_items:
                        if not isinstance(item, dict):
                            continue
                        mid = str(item.get("id", "")).strip()
                        if not mid:
                            continue
                        merged[mid] = {
                            "id": mid,
                            "owned_by": str(item.get("owned_by", "") or ""),
                            "source": "strata",
                        }
                else:
                    error = "Unexpected /models response format."
        except Exception as exc:
            detail = str(exc).strip()
            error = detail or f"{type(exc).__name__}: failed to reach {self._models_endpoint()}"

        for configured in [
            self.settings.llm_model,
            self.settings.llm_plan_model,
            *self.settings.available_models_list,
        ]:
            mid = (configured or "").strip()
            if mid and mid not in merged:
                merged[mid] = {
                    "id": mid,
                    "owned_by": "",
                    "source": "config",
                }

        return {
            "models": list(merged.values()),
            "default_model": self.settings.llm_model,
            "default_plan_model": self.settings.llm_plan_model.strip() or None,
            "strata_reachable": strata_reachable,
            "error": error,
        }

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        on_content_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": (model or "").strip() or self.settings.llm_model,
            "messages": messages,
            "temperature": self.settings.llm_temperature,
            "stream": self.settings.llm_stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        timeout = httpx.Timeout(
            connect=15.0,
            read=self.settings.llm_timeout_sec,
            write=30.0,
            pool=15.0,
        )

        async with httpx.AsyncClient(timeout=timeout) as client:
            if not self.settings.llm_stream:
                resp = await client.post(self._endpoint(), headers=headers, json=payload)
                resp.raise_for_status()
                return await self._parse_non_stream(
                    resp.json(),
                    on_content_delta=on_content_delta,
                    on_reasoning_delta=on_reasoning_delta,
                )

            return await self._stream_request(
                client,
                headers,
                payload,
                on_content_delta=on_content_delta,
                on_reasoning_delta=on_reasoning_delta,
            )

    async def _parse_non_stream(
        self,
        data: dict[str, Any],
        *,
        on_content_delta: DeltaCallback | None,
        on_reasoning_delta: DeltaCallback | None,
    ) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("LLM returned no choices.")
        message = choices[0].get("message") or {}
        raw_content = message.get("content") or ""
        raw_reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        content, reasoning = _extract_nonstream_think(raw_content, raw_reasoning)

        if reasoning and on_reasoning_delta:
            await on_reasoning_delta(reasoning)
        if content and on_content_delta:
            await on_content_delta(content)

        tool_calls: list[LLMToolCall] = []
        for idx, tc in enumerate(message.get("tool_calls") or []):
            fn = tc.get("function") or {}
            tc_id = tc.get("id") or f"call_{idx}_{uuid.uuid4().hex[:8]}"
            name = fn.get("name") or ""
            args = fn.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args or {}, ensure_ascii=False)
            tool_calls.append(LLMToolCall(id=tc_id, name=name, arguments=args))

        return LLMResponse(content=content, reasoning=reasoning, tool_calls=tool_calls)

    async def _stream_request(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        on_content_delta: DeltaCallback | None,
        on_reasoning_delta: DeltaCallback | None,
    ) -> LLMResponse:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        splitter = _ThinkTagSplitter()

        async with client.stream("POST", self._endpoint(), headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise RuntimeError(f"LLM API error {resp.status_code}: {body[:1000]}")

            async for line in resp.aiter_lines():
                stripped = line.strip()
                if not stripped or stripped.startswith(":"):
                    continue
                if not stripped.startswith("data:"):
                    continue
                raw_data = stripped[5:].strip()
                if raw_data == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw_data)
                except json.JSONDecodeError:
                    continue

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                # Explicit reasoning_content field (Qwen / DeepSeek / Strata style)
                reasoning_chunk = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning_chunk:
                    reasoning_parts.append(reasoning_chunk)
                    if on_reasoning_delta:
                        await on_reasoning_delta(reasoning_chunk)

                # Standard content (also split inline <think>...</think> blocks)
                content_chunk = delta.get("content")
                if content_chunk:
                    for kind, piece in splitter.feed(content_chunk):
                        if kind == "reasoning":
                            reasoning_parts.append(piece)
                            if on_reasoning_delta:
                                await on_reasoning_delta(piece)
                        else:
                            content_parts.append(piece)
                            if on_content_delta:
                                await on_content_delta(piece)

                # Incremental tool_calls accumulation
                for tc_delta in delta.get("tool_calls") or []:
                    idx = int(tc_delta.get("index", 0))
                    entry = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc_delta.get("id"):
                        entry["id"] = str(tc_delta["id"])
                    fn = tc_delta.get("function") or {}
                    if fn.get("name"):
                        entry["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        entry["arguments"] += str(fn["arguments"])

        for kind, piece in splitter.flush():
            if kind == "reasoning":
                reasoning_parts.append(piece)
                if on_reasoning_delta:
                    await on_reasoning_delta(piece)
            else:
                content_parts.append(piece)
                if on_content_delta:
                    await on_content_delta(piece)

        tool_calls: list[LLMToolCall] = []
        for idx in sorted(tc_acc):
            entry = tc_acc[idx]
            tc_id = entry["id"] or f"call_{idx}_{uuid.uuid4().hex[:8]}"
            tool_calls.append(
                LLMToolCall(
                    id=tc_id,
                    name=entry["name"],
                    arguments=entry["arguments"] or "{}",
                )
            )

        return LLMResponse(
            content="".join(content_parts),
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
        )
