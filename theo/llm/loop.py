"""The shared "LLM <-> tools" loop used by both voice and text turns."""
from __future__ import annotations

import asyncio
import logging
import re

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
) -> str:
    """Call the model, run requested tools, repeat until it answers in text."""
    tools = registry.schemas()
    for _iteration in range(cfg.nim_max_tool_iterations):
        response = await asyncio.to_thread(nim.chat, history.messages, tools)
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
