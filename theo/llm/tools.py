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
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import discord

from theo import clock
from theo.access import Level

if TYPE_CHECKING:
    from theo.bot import TheoBot
    from theo.voice.session import VoiceSession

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
    # added for permissioned tools
    bot: "TheoBot | None" = None
    session: "VoiceSession | None" = None
    level: Level = Level.GUEST  # access level of whoever is speaking
    turn_id: int = 0  # increases with every turn; confirmations must come from a later one


class ToolRegistry:
    """Registry mapping tool names -> (schema, async function)."""

    def __init__(self) -> None:
        self._tools: dict[str, tuple[dict, ToolFunc, Level]] = {}

    def register(
        self, schema: dict, min_level: Level = Level.GUEST
    ) -> Callable[[ToolFunc], ToolFunc]:
        """Register a tool. ``min_level`` is the lowest access level allowed to run it;
        the model is told about the requirement so it can explain a refusal."""
        name = schema["function"]["name"]
        if min_level > Level.GUEST:
            fn_schema = schema["function"]
            fn_schema["description"] += f" Requires access level '{min_level.label}' or higher."

        def decorator(fn: ToolFunc) -> ToolFunc:
            self._tools[name] = (schema, fn, min_level)
            log.debug("registered tool %s (%s)", name, min_level.label)
            return fn

        return decorator

    def schemas(self) -> list[dict]:
        return [schema for schema, _, _ in self._tools.values()]

    def min_level(self, name: str) -> Level | None:
        entry = self._tools.get(name)
        return entry[2] if entry else None

    def names(self) -> list[str]:
        return list(self._tools)

    async def execute(self, name: str, arguments: dict, ctx: ToolContext) -> str:
        """Runs a tool and always returns a string for the model (never raises)."""
        if name not in self._tools:
            return f"ERROR: unknown tool '{name}'"
        _, fn, needed = self._tools[name]
        if ctx.level < needed:
            who = getattr(ctx.speaker, "display_name", "this person")
            log.info("tool %s denied for %s (%s < %s)", name, who, ctx.level.label, needed.label)
            return (
                f"PERMISSION DENIED: '{name}' needs access level '{needed.label}' but {who} "
                f"is '{ctx.level.label}'. Tell them politely; a server admin can grant a role "
                "access with /access."
            )
        try:
            result = await fn(ctx, arguments or {})
            log.info("tool %s(%s) -> %s", name, arguments, (result or "")[:150])
            hud = getattr(ctx.bot, "hud", None)
            if hud is not None and ctx.guild is not None:
                hud.tool(ctx.guild.id, name, result)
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
        tz = ctx.bot.cfg.timezone if ctx.bot is not None else ""
        return f"It is {clock.describe(tz)}."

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

    # ------------------------------------------------------------------
    # permissioned tools: these change how Theo behaves
    # ------------------------------------------------------------------

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "who_am_i",
                "description": (
                    "Tell who is speaking right now: their name, Discord roles and what "
                    "they are allowed to make Theo do."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    )
    async def who_am_i(ctx: ToolContext, args: dict) -> str:
        who = ctx.speaker
        if who is None:
            return "Unknown speaker."
        roles = [r.name for r in getattr(who, "roles", []) if r.name != "@everyone"]
        return (
            f"{who.display_name} (username {who.name}) has access level '{ctx.level.label}'. "
            f"Discord roles: {', '.join(roles) or 'none'}."
        )

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "list_voices",
                "description": (
                    "Search the speech voices Theo can use. Filter by gender (Female/Male), "
                    "language (English, Sinhala, Tamil, German...) and country "
                    "(United States, Sri Lanka, India...). Returns a few matches and the total."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "gender": {"type": "string", "description": "Female or Male"},
                        "language": {"type": "string", "description": "e.g. English, Tamil, de"},
                        "country": {"type": "string", "description": "e.g. Sri Lanka, Australia"},
                    },
                    "required": [],
                },
            },
        }
    )
    async def list_voices(ctx: ToolContext, args: dict) -> str:
        catalog = ctx.bot.voices if ctx.bot else None
        if catalog is None or not len(catalog):
            return "The voice list is not available right now."
        found = catalog.search(
            gender=str(args.get("gender") or ""),
            language=str(args.get("language") or ""),
            country=str(args.get("country") or ""),
            limit=500,
        )
        if not found:
            return (
                "No voice matches that. Languages: "
                + ", ".join(catalog.languages()[:40])
                + ". Try fewer filters."
            )
        shown = ", ".join(f"{v['name']} ({v['gender'].lower()}, {v['country']})" for v in found[:6])
        return f"{len(found)} matching voices. First ones: {shown}."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "change_voice",
                "description": (
                    "Change Theo's speaking voice. Give an exact voice name, OR describe it "
                    "with gender / language / country (e.g. a male Australian English voice). "
                    "The new voice is used from the very next sentence, including your reply."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "voice": {"type": "string", "description": "Exact name, e.g. en-GB-RyanNeural"},
                        "gender": {"type": "string", "description": "Female or Male"},
                        "language": {"type": "string", "description": "e.g. English, Sinhala"},
                        "country": {"type": "string", "description": "e.g. United Kingdom"},
                        "pick": {
                            "type": "integer",
                            "description": "Which match to take when several fit (1 = first, 2 = next...)",
                        },
                    },
                    "required": [],
                },
            },
        },
        min_level=Level.TRUSTED,
    )
    async def change_voice(ctx: ToolContext, args: dict) -> str:
        bot = ctx.bot
        if bot is None or not len(bot.voices):
            return "The voice list is not available right now."
        name = str(args.get("voice") or "").strip()
        if name:
            chosen = bot.voices.get(name)
            if chosen is None:
                close = bot.voices.search(name, limit=5)
                hint = ", ".join(v["name"] for v in close)
                return f"No voice called '{name}'." + (f" Did you mean: {hint}?" if hint else "")
            matches = [chosen]
        else:
            matches = bot.voices.search(
                gender=str(args.get("gender") or ""),
                language=str(args.get("language") or ""),
                country=str(args.get("country") or ""),
                limit=500,
            )
            if not (args.get("gender") or args.get("language") or args.get("country")):
                return "Tell me a voice name, or at least a gender, language or country."
            if not matches:
                return "No voice matches that description."
        try:
            pick = max(1, int(args.get("pick") or 1))
        except (TypeError, ValueError):
            pick = 1
        chosen = matches[min(pick, len(matches)) - 1]
        bot.settings.set(tts_voice_override=chosen["name"])
        extra = f" ({len(matches) - 1} other matches; ask for the next one if you want)." if len(matches) > 1 else "."
        return (
            f"Voice changed to {chosen['name']} ({chosen['gender'].lower()}, "
            f"{chosen['language']}, {chosen['country']}){extra}"
        )

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "set_voice_style",
                "description": (
                    "Adjust how Theo's voice sounds: speed, pitch and volume. Any may be omitted. "
                    "Set reset=true to restore the defaults."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "speed_percent": {"type": "integer", "description": "-50 (slower) to 100 (faster)"},
                        "pitch_hz": {"type": "integer", "description": "-50 (deeper) to 50 (higher)"},
                        "volume_percent": {"type": "integer", "description": "-50 to 50"},
                        "reset": {"type": "boolean"},
                    },
                    "required": [],
                },
            },
        },
        min_level=Level.TRUSTED,
    )
    async def set_voice_style(ctx: ToolContext, args: dict) -> str:
        bot = ctx.bot
        if bot is None:
            return "Settings are not available."
        if args.get("reset"):
            bot.settings.reset("tts_rate", "tts_pitch", "tts_volume")
            return "Speed, pitch and volume are back to normal."
        changes: dict[str, str] = {}

        def clamp(key: str, lo: int, hi: int) -> int | None:
            if args.get(key) is None:
                return None
            try:
                return max(lo, min(hi, int(args[key])))
            except (TypeError, ValueError):
                return None

        if (v := clamp("speed_percent", -50, 100)) is not None:
            changes["tts_rate"] = f"{v:+d}%"
        if (v := clamp("pitch_hz", -50, 50)) is not None:
            changes["tts_pitch"] = f"{v:+d}Hz"
        if (v := clamp("volume_percent", -50, 50)) is not None:
            changes["tts_volume"] = f"{v:+d}%"
        if not changes:
            return "Nothing to change: give speed_percent, pitch_hz, volume_percent or reset."
        bot.settings.set(**changes)
        return "Voice style updated: " + ", ".join(f"{k[4:]} {v}" for k, v in changes.items()) + "."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "leave_voice_channel",
                "description": (
                    "Disconnect Theo from the voice channel. Theo says a short goodbye first, "
                    "so write that goodbye as your reply."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        min_level=Level.TRUSTED,
    )
    async def leave_voice_channel(ctx: ToolContext, args: dict) -> str:
        if ctx.session is None:
            return "Theo is not in a voice channel."
        ctx.session.request_leave()
        return "OK. Theo disconnects right after your reply, so just say a brief goodbye."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "reset_conversation",
                "description": "Forget the conversation so far and start fresh.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        min_level=Level.TRUSTED,
    )
    async def reset_conversation(ctx: ToolContext, args: dict) -> str:
        if ctx.session is not None:
            ctx.session.request_reset()
        return "OK. Memory will be cleared once you have replied."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "set_wake_mode",
                "description": (
                    "Choose when Theo needs to hear his name: 'auto' (only when 2+ people are "
                    "in the channel), 'always', or 'off' (answer everything)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"mode": {"type": "string", "enum": ["auto", "always", "off"]}},
                    "required": ["mode"],
                },
            },
        },
        min_level=Level.ADMIN,
    )
    async def set_wake_mode(ctx: ToolContext, args: dict) -> str:
        mode = str(args.get("mode", "")).lower()
        if mode not in {"auto", "always", "off"} or ctx.bot is None:
            return "Mode must be auto, always or off."
        ctx.bot.settings.set(wake_mode=mode)
        return f"Wake mode is now {mode}."

    # ------------------------------------------------------------------
    # memory tools
    # ------------------------------------------------------------------

    def _private_ok(ctx: ToolContext) -> bool:
        # private memories are only voiced when the person is alone with Theo (or in a DM)
        if ctx.guild is None:
            return True
        others = [m for m in ctx.voice_members if m.id != getattr(ctx.speaker, "id", 0)]
        return bool(ctx.voice_members) and not others

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "remember",
                "description": (
                    "Save something worth keeping long-term, when someone asks you to remember it or tells you "
                    "something important about themselves (name, job, plans, likes, boundaries). Don't use it for "
                    "small talk, and never for passwords or secrets. Normal chats are remembered automatically."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "fact": {"type": "string", "description": "Short statement, e.g. 'Alex has a driving test on Friday'"},
                        "about": {"type": "string", "description": "Whose fact: omit for the speaker; a name, or 'group'"},
                        "private": {"type": "boolean", "description": "True for sensitive things to mention only one-on-one"},
                    },
                    "required": ["fact"],
                },
            },
        },
        min_level=Level.MEMBER,
    )
    async def remember(ctx: ToolContext, args: dict) -> str:
        if ctx.bot is None or ctx.speaker is None:
            return "Memory is not available."
        return ctx.bot.memory.remember(
            ctx.speaker, ctx.guild, str(args.get("fact") or ""), about=str(args.get("about") or ""),
            private=bool(args.get("private")), can_write_others=ctx.level >= Level.TRUSTED)

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "recall",
                "description": (
                    "Look up what you remember about a topic or person (e.g. 'Sam's favourite game', 'game night'). "
                    "Your system notes already hold the most relevant memories, so use this only to dig deeper."
                ),
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            },
        },
        min_level=Level.MEMBER,
    )
    async def recall(ctx: ToolContext, args: dict) -> str:
        if ctx.bot is None or ctx.speaker is None:
            return "Memory is not available."
        return ctx.bot.memory.recall(ctx.speaker, ctx.guild, [ctx.speaker, *ctx.voice_members],
                                     str(args.get("query") or ""), private_ok=_private_ok(ctx))

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "forget",
                "description": (
                    "Forget something you remember about the speaker, when they ask you to forget or stop using it. "
                    "If several memories match you'll get the options: ask which one. Set permanently=true only if "
                    "they want it erased completely."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"what": {"type": "string"}, "permanently": {"type": "boolean"}},
                    "required": ["what"],
                },
            },
        },
        min_level=Level.MEMBER,
    )
    async def forget(ctx: ToolContext, args: dict) -> str:
        if ctx.bot is None or ctx.speaker is None:
            return "Memory is not available."
        return ctx.bot.memory.forget(ctx.speaker, str(args.get("what") or ""), permanently=bool(args.get("permanently")))

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "what_do_you_know_about_me",
                "description": "Tell the speaker what you remember about them.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        min_level=Level.MEMBER,
    )
    async def what_do_you_know_about_me(ctx: ToolContext, args: dict) -> str:
        if ctx.bot is None or ctx.speaker is None:
            return "Memory is not available."
        return ctx.bot.memory.profile(ctx.speaker, ctx.guild, private_ok=_private_ok(ctx))

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "set_nickname",
                "description": "Remember what the speaker likes to be called.",
                "parameters": {"type": "object", "properties": {"nickname": {"type": "string"}}, "required": ["nickname"]},
            },
        },
        min_level=Level.MEMBER,
    )
    async def set_nickname(ctx: ToolContext, args: dict) -> str:
        if ctx.bot is None or ctx.speaker is None:
            return "Memory is not available."
        return ctx.bot.memory.set_nickname(ctx.speaker, str(args.get("nickname") or ""))

    # ------------------------------------------------------------------
    # HUD
    # ------------------------------------------------------------------

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "show_on_hud",
                "description": (
                    "Put something on the HUD screen that people in the call can see, e.g. a list, a result or notes "
                    "('show that on screen'). Anyone watching can read it: never put private or sensitive "
                    "information there. Keep the body short."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "body": {"type": "string", "description": "Plain text; use new lines for lists"},
                        "kind": {"type": "string", "enum": ["text", "list", "code", "metric"]},
                        "clear_first": {"type": "boolean", "description": "Remove the other panels first"},
                    },
                    "required": ["title", "body"],
                },
            },
        },
        min_level=Level.MEMBER,
    )
    async def show_on_hud(ctx: ToolContext, args: dict) -> str:
        hud = getattr(ctx.bot, "hud", None)
        if hud is None or ctx.guild is None:
            return "The HUD is not running."
        from theo.memory import safety

        body = str(args.get("body") or "")
        if safety.contains_secret(body):
            return "That looks like a secret, so I won't put it on screen."
        if args.get("clear_first"):
            hud.clear_panels(ctx.guild.id)
        hud.panel(ctx.guild.id, str(args.get("title") or "Note"), body, str(args.get("kind") or "text"))
        return "It's on the HUD now."

    from theo.llm import discord_tools  # imported here: it needs ToolRegistry from this module

    discord_tools.register(registry)
    return registry
