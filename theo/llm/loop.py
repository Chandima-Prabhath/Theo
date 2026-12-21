"""The shared "LLM <-> tools" loop used by both voice and text turns."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from theo.config import Config
from theo.llm.client import NIMClient
from theo.llm.history import ConversationHistory
from theo.llm.tools import ToolContext, ToolRegistry

log = logging.getLogger("theo.llm.loop")

# the model replies with this when it decides a remark was not meant for it
SILENT_TOKEN = "<silent>"
_SILENT_RE = re.compile(r"^\W*(?:<\s*)?silent(?:\s*>)?\W*$", re.IGNORECASE)


def is_silent(reply: str | None) -> bool:
    """True when the model chose to stay quiet (also tolerates ``silent`` / ``[silent]``)."""
    return bool(reply) and bool(_SILENT_RE.match(reply.strip()))


async def run_llm_turn(
    cfg: Config,
    nim: NIMClient,
    registry: ToolRegistry,
    history: ConversationHistory,
    ctx: ToolContext,
    *,
    empty_reply: str,
    tangled_reply: str,
    max_iterations: int | None = None,
    max_tokens: int | None = None,
) -> str:
    """Call the model, run requested tools, repeat until it answers in text.

    ``max_tokens`` defaults to at least 1200 so a tool call carrying real content (a
    desk note, a little HTML app) is not cut off half way; spoken answers stay short
    because the prompt asks for that, not because of a hard cap.
    """
    tools = registry.schemas()
    limit = max(cfg.nim_max_tokens, 1200) if max_tokens is None else max_tokens
    for _iteration in range(max_iterations or cfg.nim_max_tool_iterations):
        t0 = time.monotonic()
        response = await asyncio.to_thread(nim.chat, history.messages, tools, max_tokens=limit)
        _debug(ctx, nim, history, response, time.monotonic() - t0, _iteration)
        if response.reasoning:
            log.debug("model reasoning: %s", response.reasoning[:400])
        if response.tool_calls:
            history.add_raw(
                {
                    "role": "assistant",
                    "content": response.content or "",
                    "tool_calls": [tc.to_api() for tc in response.tool_calls],
                }
            )
            for tc in response.tool_calls:
                result = await registry.execute(tc.name, tc.arguments, ctx)
                history.add_raw({"role": "tool", "tool_call_id": tc.id, "content": result})
            continue
        if response.text:
            history.add("assistant", response.text)
            return response.text
        return empty_reply
    return tangled_reply


def _debug(ctx: ToolContext, nim, history: ConversationHistory, response, seconds: float, step: int) -> None:
    """One line in the admin console per model call: what went in, what came out, how long it took."""
    hud = getattr(ctx.bot, "hud", None)
    if hud is None:
        return
    try:
        msgs = history.messages
        system = next((m.get("content", "") for m in msgs if m.get("role") == "system"), "")
        tail = [{"role": m.get("role"), "content": str(m.get("content") or "")[:600],
                 "tools": [tc["function"]["name"] for tc in m.get("tool_calls", [])] or None} for m in msgs[-6:] if m.get("role") != "system"]
        hud.debug(
            "llm", f"{getattr(nim, 'active', '?')} · {seconds:.1f}s" + (f" · step {step + 1}" if step else ""),
            provider=getattr(nim, "active", None), model=getattr(nim, "last_model", None), seconds=round(seconds, 2),
            tool_calls=[tc.name for tc in response.tool_calls], reply=(response.text or "")[:1500],
            usage=response.usage, system=system[:7000], tail=tail, n_messages=len(msgs),
        )
    except Exception:  # noqa: BLE001 - debugging must never break a turn
        pass
