"""Tool registry: OpenAI-style schemas + async executors with Discord context.

Add a tool by decorating an async function with ``registry.register(schema)``;
it is then automatically advertised to the LLM and executed with a
``ToolContext`` describing the current call.
"""
from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable

import discord

log = logging.getLogger("theo.tools")

ToolFunc = Callable[["ToolContext", dict[str, Any]], Awaitable[str]]


@dataclass
class ToolContext:
    """Snapshot of the Discord state a tool may need."""

    guild: discord.Guild | None = None
    voice_channel: discord.VoiceChannel | None = None
    voice_members: list[discord.Member] = field(default_factory=list)
    speaker: discord.abc.User | None = None
    bot_user: discord.ClientUser | None = None
    text_channel: discord.abc.Messageable | None = None


class ToolRegistry:
    """Registry mapping tool names -> (schema, async function)."""

    def __init__(self) -> None:
        self._tools: dict[str, tuple[dict, ToolFunc]] = {}

    def register(self, schema: dict) -> Callable[[ToolFunc], ToolFunc]:
        name = schema["function"]["name"]

        def decorator(fn: ToolFunc) -> ToolFunc:
            self._tools[name] = (schema, fn)
            log.debug("registered tool %s", name)
            return fn

        return decorator

    def schemas(self) -> list[dict]:
        return [schema for schema, _ in self._tools.values()]

    def names(self) -> list[str]:
        return list(self._tools)

    async def execute(self, name: str, arguments: dict, ctx: ToolContext) -> str:
        """Runs a tool and always returns a string for the model (never raises)."""
        if name not in self._tools:
            return f"ERROR: unknown tool '{name}'"
        _, fn = self._tools[name]
        try:
            result = await fn(ctx, arguments or {})
            log.info("tool %s(%s) -> %s", name, arguments, (result or "")[:150])
            return result
        except Exception as exc:  # noqa: BLE001 - tools must not crash a turn
            log.exception("tool %s failed", name)
            return f"ERROR: tool '{name}' failed: {exc}"


def build_default_registry() -> ToolRegistry:
    """The tools shipped with the Theo foundation."""
    registry = ToolRegistry()

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "list_voice_members",
                "description": (
                    "List the human members currently in the Discord voice channel "
                    "with Theo, using their display names."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    )
    async def list_voice_members(ctx: ToolContext, args: dict) -> str:
        humans = [m for m in ctx.voice_members if not getattr(m, "bot", False)]
        if not humans:
            return "The voice channel is empty (besides Theo)."
        names = ", ".join(m.display_name for m in humans)
        return f"Currently in the voice channel: {names} ({len(humans)} humans)."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "get_voice_channel_info",
                "description": (
                    "Get information about the voice channel Theo is connected to: "
                    "name, server, member count and user limit."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    )
    async def get_voice_channel_info(ctx: ToolContext, args: dict) -> str:
        channel = ctx.voice_channel
        if channel is None:
            return "Theo is not connected to a voice channel."
        humans = [m for m in ctx.voice_members if not getattr(m, "bot", False)]
        limit = channel.user_limit or "no limit"
        return (
            f"Voice channel '{channel.name}' on server "
            f"'{ctx.guild.name if ctx.guild else 'unknown'}', "
            f"{len(humans)} human members connected, user limit: {limit}."
        )

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "get_current_time",
                "description": "Get the current local date and time on Theo's host.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    )
    async def get_current_time(ctx: ToolContext, args: dict) -> str:
        now = datetime.now().astimezone()
        return f"It is {now:%A, %Y-%m-%d %H:%M} ({now.tzname()}), on Theo's host clock."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "roll_dice",
                "description": "Roll dice, e.g. '2d6' for two six-sided dice.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "notation": {
                            "type": "string",
                            "description": "Dice notation like 2d6 or 1d20.",
                        }
                    },
                    "required": ["notation"],
                },
            },
        }
    )
    async def roll_dice(ctx: ToolContext, args: dict) -> str:
        notation = str(args.get("notation", "1d6")).strip().lower()
        match = re.fullmatch(r"(\d{1,3})d(\d{1,4})", notation)
        if not match:
            return f"Invalid dice notation '{notation}'. Use e.g. 2d6."
        count, sides = int(match.group(1)), int(match.group(2))
        count = min(count, 100)
        sides = max(2, min(sides, 1000))
        rolls = [random.randint(1, sides) for _ in range(count)]
        return f"Rolled {count}d{sides}: {rolls} = {sum(rolls)}."

    return registry
