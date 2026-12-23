"""Synchronous OpenAI-compatible chat clients (NVIDIA NIM and Ollama) with
streaming, tool-call accumulation and a small retry layer.

``NIMClient`` talks to NVIDIA's hosted endpoint, ``OllamaClient`` to a local
Ollama server (the self-hosted backup). Both return the same ``NIMResponse``;
``theo.llm.failover.FailoverLLM`` chains them.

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
import re
import time
from dataclasses import dataclass, field

import requests

from theo.config import Config
from theo.llm.pacer import LLMPacer, has_media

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
        # some small reasoning models leak <think>...</think> into the content
        return _THINK_RE.sub("", self.content).strip()


_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)


def _parse_args(raw) -> dict:
    """Tool arguments arrive as a JSON string (NIM) or already as an object (Ollama)."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {"_raw": raw if isinstance(raw, str) else ""}
    return value if isinstance(value, dict) else {"_raw": raw}


class NIMError(RuntimeError):
    pass


MEDIA_REFUSAL = "I can only process text right now."


class NIMClient:
    """Small, dependency-light client for an OpenAI-style chat/completions endpoint.

    This class is the NVIDIA NIM provider; subclasses override the few hooks
    below (``model``, ``timeout``, ``extra_payload``...) for other servers.
    """

    name = "nim"

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.url = self._base_url().rstrip("/") + "/chat/completions"
        self.pacer: LLMPacer | None = None  # set by FailoverLLM for the hosted API; the local server needs none
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json", **self._auth_headers()})

    # ---- provider hooks (overridden by OllamaClient)

    def _base_url(self) -> str:
        return self.cfg.nim_base_url

    def _auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.cfg.nvidia_api_key}"}

    @property
    def model(self) -> str:
        return self.cfg.nim_model

    @property
    def timeout_s(self) -> float:
        return self.cfg.nim_timeout_s

    def _extra_payload(self) -> dict:
        return {"reasoning_effort": self.cfg.nim_reasoning_effort} if self.cfg.nim_reasoning_effort else {}

    # ------------------------------------------------------------------ API

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        stream: bool = True,
        temperature: float | None = None,
        max_tokens: int | None = None,
        attempts: int = 2,
    ) -> NIMResponse:
        if has_media(messages):  # text-only model: refuse before it costs a request or a token
            if self.pacer is not None:
                self.pacer.refused()
            log.warning("%s: refused a non-text payload", self.name)
            return NIMResponse(content=MEDIA_REFUSAL, finish_reason="refused")
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.cfg.nim_temperature if temperature is None else temperature,
            "top_p": 1,
            "max_tokens": self.cfg.nim_max_tokens if max_tokens is None else max_tokens,
            "stream": stream,
        }
        payload.update(self._extra_payload())
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        pacer = self.pacer
        est = pacer.estimate(messages, tools, payload["max_tokens"]) if pacer else 0
        last_error: str | None = None
        for attempt in range(max(1, attempts)):
            ticket, t0 = (pacer.acquire(est) if pacer else None), time.monotonic()
            try:
                headers = {"Accept": "text/event-stream" if stream else "application/json"}
                r = self._session.post(
                    self.url, json=payload, headers=headers, stream=stream,
                    timeout=(5, self.timeout_s),
                )
                if r.status_code == 200:
                    out = self._parse_stream(r) if stream else self._parse_json(r)
                    if pacer:
                        pacer.done(ticket, out.usage, time.monotonic() - t0)
                    return out
                last_error = f"HTTP {r.status_code}: {r.text[:300]}"
                if pacer:
                    pacer.failed(ticket, timeout=r.status_code == 429)
                if r.status_code in {429, 500, 502, 503, 504}:
                    wait = 2.0 * (attempt + 1)
                    if attempt + 1 < attempts:
                        log.warning("%s %s; retrying in %.0fs", self.name, last_error, wait)
                        time.sleep(wait)
                    continue
                raise NIMError(last_error)
            except requests.RequestException as exc:
                last_error = str(exc)
                if pacer and ticket is not None:
                    # a timeout means we were throttled: back off, and do not hammer it again right away
                    pacer.failed(ticket, timeout=isinstance(exc, (requests.Timeout, requests.ConnectionError)))
                if attempt + 1 < attempts and not (pacer and isinstance(exc, requests.Timeout)):
                    log.warning("%s request error; retrying: %s", self.name, last_error)
                    time.sleep(2.0 * (attempt + 1))
                elif pacer and isinstance(exc, requests.Timeout):
                    break  # never retry a timeout straight away
        raise NIMError(f"{self.name} request failed: {last_error}")

    # -------------------------------------------------------------- parsing

    @staticmethod
    def _parse_json(r: requests.Response) -> NIMResponse:
        body = r.json()
        choice = (body.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function", {})
            tool_calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{len(tool_calls)}",
                    name=fn.get("name", ""),
                    arguments=_parse_args(fn.get("arguments")),
                )
            )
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
            tool_calls.append(
                ToolCall(id=slot["id"] or f"call_{idx}", name=slot["name"], arguments=_parse_args(slot["args"]))
            )
        return NIMResponse(
            content="".join(content_parts),
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage,
        )


class OllamaClient(NIMClient):
    """Self-hosted backup: a local Ollama server's OpenAI-compatible endpoint.

    Meant for small CPU-friendly models (see OLLAMA_MODEL in .env.example).
    Differences from NIM handled here: no API key, no ``reasoning_effort``,
    non-streamed requests when tools are offered (the most portable way to get
    tool calls out of Ollama), and a one-time retry without tools for models
    that do not support them.
    """

    name = "ollama"

    def __init__(self, cfg: Config) -> None:
        self._no_tools_for: str | None = None  # model that rejected tools
        super().__init__(cfg)

    def _base_url(self) -> str:
        return self.cfg.ollama_base_url.rstrip("/") + "/v1"

    def _auth_headers(self) -> dict:
        return {}

    @property
    def model(self) -> str:
        return self.cfg.ollama_model

    @property
    def timeout_s(self) -> float:
        return self.cfg.ollama_timeout_s

    def _extra_payload(self) -> dict:
        return {}

    def chat(self, messages, tools=None, *, stream: bool = True, **kw) -> NIMResponse:
        if tools and self._no_tools_for == self.model:
            tools = None
        try:
            return super().chat(messages, tools, stream=stream and not tools, **kw)
        except NIMError as exc:
            if tools and "does not support tools" in str(exc):
                log.warning("ollama model %s has no tool support; continuing without tools", self.model)
                self._no_tools_for = self.model
                return super().chat(messages, None, stream=stream, **kw)
            raise

    # ---- health ----

    def probe(self) -> str:
        """One line for the startup log / /status: is the server up and the model pulled?"""
        try:
            r = self._session.get(self.cfg.ollama_base_url.rstrip("/") + "/api/tags", timeout=3)
            r.raise_for_status()
            names = [m.get("name", "") for m in r.json().get("models", [])]
        except (requests.RequestException, ValueError) as exc:
            return f"server not reachable at {self.cfg.ollama_base_url} ({exc.__class__.__name__})"
        wanted = self.model if ":" in self.model else self.model + ":latest"
        if wanted in names or self.model in names:
            return f"ready, model {self.model} is pulled"
        return f"server is up but model {self.model} is missing: run `ollama pull {self.model}`"
