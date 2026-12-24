"""Tool registry: OpenAI-style schemas + async executors with Discord context.

Add a tool by decorating an async function with ``registry.register(schema)``;
it is then automatically advertised to the LLM and executed with a
``ToolContext`` describing the current call.
"""
from __future__ import annotations

import json
import logging
import time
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

    def subset(self, names) -> "ToolRegistry":
        """A new registry holding only ``names`` (used for Theo's free-time episodes)."""
        sub = ToolRegistry()
        for n in names:
            if n in self._tools:
                sub._tools[n] = self._tools[n]
        return sub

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
        hud = getattr(ctx.bot, "hud", None)
        t0 = time.monotonic()
        try:
            result = await fn(ctx, arguments or {})
            log.info("tool %s(%s) -> %s", name, arguments, (result or "")[:150])
            if hud is not None:
                hud.tool(getattr(ctx.guild, "id", None), name, result)
                _debug_tool(hud, name, arguments, result, time.monotonic() - t0, ctx, ok=True)
            return result
        except Exception as exc:  # noqa: BLE001 - tools must not crash a turn
            log.exception("tool %s failed", name)
            if hud is not None:
                _debug_tool(hud, name, arguments, f"{exc.__class__.__name__}: {exc}", time.monotonic() - t0, ctx, ok=False)
            return f"ERROR: tool '{name}' failed: {exc}"


def _debug_tool(hud, name: str, arguments: dict, result: str, seconds: float, ctx: "ToolContext", ok: bool) -> None:
    try:
        who = getattr(ctx.speaker, "display_name", None) or ("free time" if ctx.turn_id == -1 else "?")
        hud.debug("tool" if ok else "error", name, args=json.dumps(arguments or {}, default=str)[:1500],
                  result=str(result or "")[:2000], seconds=round(seconds, 2), who=who)
    except Exception:  # noqa: BLE001
        pass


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
        tts = getattr(ctx.bot, "tts", None)
        phonon = list(getattr(getattr(tts, "phonon", None), "voices", []) or [])
        local = ""
        if phonon and not (args.get("gender") or args.get("country")):
            local = f"Fast local (Phonon) voices: {', '.join(phonon[:30])}. "
        if catalog is None or not len(catalog):
            return local + "The Edge voice list is not available right now." if local else "The voice list is not available right now."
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
        return f"{local}{len(found)} matching voices (Edge). First ones: {shown}."

    @registry.register(
        {
            "type": "function",
            "function": {
                "name": "change_voice",
                "description": (
                    "Change Theo's speaking voice. Give an exact voice name (a fast local Phonon voice like "
                    "Zoey, or an Edge voice like en-GB-RyanNeural), OR describe it "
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
        tts = getattr(bot, "tts", None)
        name = str(args.get("voice") or "").strip()
        if name and tts is not None and (hit := tts.find_voice(name)) and hit[0] == "phonon":
            tts.choose(bot.settings, hit[1])
            return f"Voice changed to {hit[1]} (fast local Phonon voice)."
        if bot is None or not len(bot.voices):
            return "The voice list is not available right now."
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
        if tts is not None:
            tts.choose(bot.settings, chosen["name"])  # also makes Edge the first engine
        else:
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
                    "Adjust how Theo's voice sounds: speed, pitch and volume. Any may be omitted "
                    "(pitch only works on Edge voices). Set reset=true to restore the defaults."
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
                    "Put something on the screen (the desk) for people to see: notes, a list, code, a number, a chart, "
                    "or a small web app. Use it whenever showing beats saying (lists, results, comparisons, drawings). "
                    "kind: text, list (one item per line), code, metric (one big number), chart ('label: number' lines), "
                    "html (a complete tiny web page that runs on the screen: games, visualisations, toys; it cannot use "
                    "the network). Give the same key to update a window in place instead of opening a new one. "
                    "Never put passwords or tokens on it."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "body": {"type": "string", "description": "The content (for html: the full page source)"},
                        "kind": {"type": "string", "enum": ["text", "list", "code", "metric", "chart", "html"]},
                        "key": {"type": "string", "description": "Reuse a key to replace that window"},
                        "clear_first": {"type": "boolean", "description": "Close the other windows first"},
                    },
                    "required": ["title", "body"],
                },
            },
        },
        min_level=Level.MEMBER,
    )
    async def show_on_hud(ctx: ToolContext, args: dict) -> str:
        hud = getattr(ctx.bot, "hud", None)
        if hud is None:
            return "The screen is not running."
        from theo.memory import safety

        body = str(args.get("body") or "")
        if not body.strip():
            return "There was nothing to show (the content came through empty)."
        if safety.contains_secret(body):
            return "That looks like a secret, so I won't put it on screen."
        if args.get("clear_first"):
            hud.close_windows("all")
        kind = str(args.get("kind") or "text")
        win = hud.window(kind, str(args.get("title") or "Note"), body, key=str(args.get("key") or "")[:40])
        note = " (it was not chartable, so it is plain text)" if kind == "chart" and win["kind"] == "text" else ""
        return "It's on the screen now." + note

    from theo.life import tools as life_tools
    from theo.llm import hud_tools
    from theo.llm import discord_tools, web_tools  # imported here: they need ToolRegistry from this module

    web_tools.register(registry)
    from theo.computer import tools as computer_tools
    computer_tools.register(registry)
    computer_tools.register_vm(registry)
    from theo.computer import widgets as computer_widgets
    computer_widgets.register(registry)
    life_tools.register(registry)
    hud_tools.register(registry)
    discord_tools.register(registry)
    return registry
