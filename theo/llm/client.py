"""Synchronous NVIDIA NIM (OpenAI-compatible) chat client with streaming,
tool-call accumulation and a small retry layer.

The public method is blocking (requests based); call it from async code via
``asyncio.to_thread``.  Validated live against
``https://integrate.api.nvidia.com/v1/chat/completions`` with the
``thinkingmachines/inkling-2-mini`` model:

* SSE deltas carry ``choices[0].delta.content`` and ``reasoning_content``
  (Theo speaks only ``content``, reasoning is logged).
* Tool calls stream as ``delta.tool_calls[{index, id, function.name,
  function.arguments}]`` fragments that must be concatenated per index.

The API key is taken from Config (env var) and is never logged.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

import requests

from theo.config import Config

log = logging.getLogger("theo.llm")


@dataclass
class ToolCall:
    """One parsed tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict

    def to_api(self) -> dict:
        """OpenAI-style assistant message entry for multi-turn tool use."""
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }


@dataclass
class NIMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict | None = None

    @property
    def text(self) -> str:
        return self.content.strip()


class NIMError(RuntimeError):
    pass


class NIMClient:
    """Small, dependency-light client for the NIM chat/completions endpoint."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.url = cfg.nim_base_url.rstrip("/") + "/chat/completions"
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {cfg.nvidia_api_key}",
                "Content-Type": "application/json",
            }
        )

    # ------------------------------------------------------------------ API

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        stream: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> NIMResponse:
        payload: dict = {
            "model": self.cfg.nim_model,
            "messages": messages,
            "temperature": self.cfg.nim_temperature if temperature is None else temperature,
            "top_p": 1,
            "max_tokens": self.cfg.nim_max_tokens if max_tokens is None else max_tokens,
            "stream": stream,
        }
        if self.cfg.nim_reasoning_effort:
            payload["reasoning_effort"] = self.cfg.nim_reasoning_effort
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        last_error: str | None = None
        for attempt in range(2):
            try:
                headers = {"Accept": "text/event-stream" if stream else "application/json"}
                r = self._session.post(
                    self.url, json=payload, headers=headers, stream=stream,
                    timeout=(5, self.cfg.nim_timeout_s),
                )
                if r.status_code == 200:
                    return self._parse_stream(r) if stream else self._parse_json(r)
                last_error = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code in {429, 500, 502, 503, 504}:
                    wait = 2.0 * (attempt + 1)
                    log.warning("NIM %s; retrying in %.0fs", last_error, wait)
                    time.sleep(wait)
                    continue
                raise NIMError(last_error)
            except requests.RequestException as exc:
                last_error = str(exc)
                log.warning("NIM request error; retrying: %s", last_error)
                time.sleep(2.0 * (attempt + 1))
        raise NIMError(f"NIM request failed after retries: {last_error}")

    # -------------------------------------------------------------- parsing

    @staticmethod
    def _parse_json(r: requests.Response) -> NIMResponse:
        body = r.json()
        choice = (body.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_raw": fn.get("arguments", "")}
            tool_calls.append(ToolCall(id=tc.get("id", ""), name=fn.get("name", ""), arguments=args))
        return NIMResponse(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or "",
            tool_calls=tool_calls,
            finish_reason=choice.get("finish_reason"),
            usage=body.get("usage"),
        )

    @staticmethod
    def _parse_stream(r: requests.Response) -> NIMResponse:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        raw_tool_calls: dict[int, dict] = {}
        finish: str | None = None
        usage: dict | None = None

        for raw in r.iter_lines():
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            usage = chunk.get("usage") or usage
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content_parts.append(delta["content"])
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if reasoning:
                reasoning_parts.append(reasoning)
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                slot = raw_tool_calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                slot["id"] += tc.get("id") or ""
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                slot["args"] += fn.get("arguments") or ""

        tool_calls: list[ToolCall] = []
        for idx in sorted(raw_tool_calls):
            slot = raw_tool_calls[idx]
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["args"]) if slot["args"] else {}
            except json.JSONDecodeError:
                args = {"_raw": slot["args"]}
            tool_calls.append(
                ToolCall(id=slot["id"], name=slot["name"], arguments=args)
            )
        return NIMResponse(
            content="".join(content_parts),
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage,
        )
