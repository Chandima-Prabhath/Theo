"""TheoBot: slash commands, text-channel fallback, voice session management.

Slash commands:
    /join    - Theo joins the voice channel you are in
    /leave   - Theo disconnects
    /status  - pipeline status and configuration
    /say     - make Theo speak a line directly (no LLM turn)
    /reset   - clear conversation memory

Text fallback: mention Theo (or DM) to talk to the same brain in text,
including tool calls, without voice.

Access: every command and tool is gated by the caller's access level, mapped
from their Discord roles (``/access``; see theo/access.py).
"""
from __future__ import annotations

import asyncio
import secrets
import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from theo.access import AccessDenied, AccessManager, Level, require
from theo.commands import register_commands, settings_text
from theo.config import Config
from theo.settings import SettingsStore
from theo import clock
from theo.llm import prompts
from theo.llm.failover import FailoverLLM
from theo.hud.bus import HudBus
from theo.hud.server import HudServer
from theo.hud.texthud import TextHud
from theo.memory.manager import MemoryManager
from theo.llm.history import ConversationHistory
from theo.llm.loop import run_llm_turn
from theo.llm.tools import ToolContext, ToolRegistry, build_default_registry
from theo.voice.session import VoiceSession
from theo.voice.stt import MoonshineSTT
from theo.voice.router import TTSRouter
from theo.voice.voices import VoiceCatalog

log = logging.getLogger("theo.bot")

MAX_MESSAGE = 1900


class TheoBot(commands.Bot):
    def __init__(self, cfg: Config) -> None:
        intents = discord.Intents.default()
        intents.voice_states = True
        intents.message_content = True
        intents.members = True  # enable "Server Members Intent" in the dev portal
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.cfg = cfg
        self.settings = SettingsStore(cfg)
        self.settings.load()  # saved /commands changes override .env
        self.access = AccessManager(cfg, self.settings)
        self._prepared = False
        self.nim = FailoverLLM(cfg)
        self.memory = MemoryManager(cfg, self.nim)
        self.hud = HudBus()
        self.text_hud = TextHud(self.hud)
        self.hud_server: HudServer | None = None
        self.stt = MoonshineSTT(cfg)
        self.voices = VoiceCatalog()
        self.tts = TTSRouter(cfg, self.voices)
        self.registry: ToolRegistry = build_default_registry()
        self.sessions: dict[int, VoiceSession] = {}
        self.text_histories: dict[int, ConversationHistory] = {}

    # -------------------------------------------------------------- lifecycle

    async def setup_hook(self) -> None:
        if self.tree.get_commands():  # re-login guard: commands already registered
            return
        bot = self
        self.tree.on_error = self._on_tree_error

        @bot.tree.command(name="join", description="Theo joins the voice channel you are in")
        @require(Level.MEMBER)
        async def join_cmd(interaction: discord.Interaction) -> None:
            await bot._cmd_join(interaction)

        @bot.tree.command(name="leave", description="Theo disconnects from voice")
        @require(Level.TRUSTED)
        async def leave_cmd(interaction: discord.Interaction) -> None:
            await bot._cmd_leave(interaction)

        @bot.tree.command(name="status", description="Show Theo's pipeline status")
        @require(Level.MEMBER)
        async def status_cmd(interaction: discord.Interaction) -> None:
            await bot._cmd_status(interaction)

        @bot.tree.command(name="say", description="Make Theo speak a line directly (no LLM turn)")
        @require(Level.TRUSTED)
        async def say_cmd(
            interaction: discord.Interaction,
            text: app_commands.Range[str, 1, 500],
        ) -> None:
            await bot._cmd_say(interaction, text)

        @bot.tree.command(name="reset", description="Clear Theo's conversation memory for this server")
        @require(Level.TRUSTED)
        async def reset_cmd(interaction: discord.Interaction) -> None:
            await bot._cmd_reset(interaction)

        register_commands(self)
        asyncio.create_task(self._warmup(), name="theo-warmup")
        asyncio.create_task(self._refresh_voices(), name="theo-voices")

    async def _prepare_guild(self, guild: discord.Guild) -> None:
        """Everything a server needs before use: commands, Theo's roles, permission check."""
        try:  # per-server commands show up instantly (global ones can lag for a long time)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("[%s] %d slash commands synced", guild.name, len(synced))
        except discord.HTTPException:
            log.exception("[%s] could not sync slash commands", guild.name)
        me = guild.me
        perms = me.guild_permissions if me else None
        if perms is not None:
            missing = [n for n in ("manage_roles", "connect", "speak", "use_voice_activation") if not getattr(perms, n)]
            if missing:
                log.warning("[%s] Theo lacks permission: %s", guild.name, ", ".join(missing))
        if self.cfg.auto_setup and perms is not None and perms.manage_roles:
            for note in await self.access.ensure_roles(guild):
                log.info("[%s] %s", guild.name, note)
        elif self.cfg.auto_setup:
            log.warning("[%s] cannot create Theo's roles: missing Manage Roles", guild.name)

    async def _prepare_all(self) -> None:
        for guild in self.guilds:
            await self._prepare_guild(guild)
        # the old global copies would show every command twice next to the per-server ones
        try:
            await self.http.bulk_upsert_global_commands(self.application_id, [])
        except discord.HTTPException:
            log.debug("could not clear global commands", exc_info=True)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self._prepare_guild(guild)

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, AccessDenied):
            msg = str(error)
        else:
            log.exception("slash command failed", exc_info=error)
            msg = "Something went wrong running that command."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass

    async def _refresh_voices(self) -> None:
        if await self.voices.refresh():
            self.tts.apply_catalog()
            override = self.cfg.tts_voice_override
            if override and self.voices.get(override) is None:
                log.warning("saved voice %s is not in the Edge voice list any more", override)

    async def _warmup(self) -> None:
        try:
            await asyncio.to_thread(self.stt.warmup)
            log.info(
                "moonshine '%s' (%s) warmed up (CPU)",
                self.cfg.stt_model,
                self.cfg.stt_language,
            )
        except Exception:  # noqa: BLE001
            log.exception("STT warmup failed; model will lazy-load on first use")

    async def _start_hud(self) -> None:
        if not self.cfg.hud_enabled:
            return
        if not self.cfg.hud_token:  # generated once, then kept in settings.json
            self.settings.set(hud_token=secrets.token_urlsafe(24))
        self.hud_server = HudServer(self.hud, self.cfg.hud_host, self.cfg.hud_port, self.cfg.hud_token)
        try:
            await self.hud_server.start()
        except OSError as exc:
            log.error("HUD could not start on %s:%s (%s)", self.cfg.hud_host, self.cfg.hud_port, exc)
            self.hud_server = None
            return
        if self.cfg.hud_host not in ("127.0.0.1", "localhost", "::1"):
            log.warning("HUD is reachable from the network (%s). Put it behind HTTPS (a reverse proxy) "
                        "because the token travels in the link.", self.cfg.hud_host)

    def hud_link(self, guild_id: int | None = None) -> str:
        base = self.cfg.hud_public_url or f"http://{'localhost' if self.cfg.hud_host in ('0.0.0.0', '::') else self.cfg.hud_host}:{self.cfg.hud_port}"
        return f"{base}/?token={self.cfg.hud_token}" + (f"&guild={guild_id}" if guild_id else "")

    async def close(self) -> None:
        if self.hud_server is not None:
            await self.hud_server.stop()
        try:
            await self.memory.stop()  # consolidate open conversations before exiting
        except Exception:  # noqa: BLE001
            log.exception("memory shutdown failed")
        try:
            await asyncio.to_thread(self.stt.close)
        except Exception:  # noqa: BLE001
            log.exception("STT close failed")
        await super().close()

    async def on_ready(self) -> None:
        log.info("logged in as %s (%s)", self.user, self.user.id)
        if self.tts.phonon.enabled:
            note = await self.tts.probe()
            (log.info if note.startswith("ready") else log.warning)("phonon tts: %s", note)
        if "ollama" in self.cfg.providers:
            note = await asyncio.to_thread(self.nim.providers["ollama"].probe)
            (log.info if note.startswith("ready") else log.warning)("ollama: %s", note)
        if not self._prepared:  # on_ready also fires after reconnects
            self._prepared = True
            self.memory.start()
            await self._start_hud()
            log.info("memory: %s", self.memory.store.stats() if self.cfg.memory_enabled else "disabled")
            await self._prepare_all()
        log.info(
            "tools: %s | wake words: %s | unlock window: %ss",
            ", ".join(self.registry.names()),
            ", ".join(self.cfg.wake_words),
            self.cfg.unlock_seconds,
        )

    # ------------------------------------------------------------ slash impl

    async def _cmd_join(self, interaction: discord.Interaction) -> None:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message(
                "Join a voice channel first, then call /join.", ephemeral=True
            )
            return
        channel = interaction.user.voice.channel
        guild = interaction.guild
        existing = self.sessions.get(guild.id)
        if existing and existing.voice and existing.voice.is_connected():
            await interaction.response.send_message(
                f"I'm already in **{existing.channel}**. "
                "Use /leave first if you want me to move.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            session = await self.start_session(guild, channel)
        except Exception as exc:  # noqa: BLE001
            log.exception("failed to start session")
            await interaction.followup.send(
                f"Failed to join: `{exc}`\nCheck the console log; the usual causes are "
                "blocked UDP, missing ffmpeg/opus, or the bot lacking Connect/Speak "
                "permission in that channel."
            )
            return
        await interaction.followup.send(
            f"Joined **{channel}** in *{guild.name}* — say **{self.cfg.wake_words[0]}** "
            f"to wake me, and I keep listening for {self.cfg.unlock_seconds}s after that. "
            "More: /status /say /reset /leave."
        )

    async def _cmd_leave(self, interaction: discord.Interaction) -> None:
        if not self.sessions.get(interaction.guild_id):
            await interaction.response.send_message(
                "I'm not in a voice channel here.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await self.teardown_session(interaction.guild_id, "/leave")
        await interaction.followup.send("Disconnected. Talk soon.")

    async def _cmd_status(self, interaction: discord.Interaction) -> None:
        session = self.sessions.get(interaction.guild_id)
        lines = [
            f"**you** access level `{self.access.level_of(interaction.user, interaction.guild).label}`",
            settings_text(self),
            *(f"**llm** {line}" for line in self.nim.status_lines()),
            f"**tools** {', '.join(self.registry.names())}",
            f"**barge-in** {'on' if self.cfg.barge_in_enabled else 'off'}",
        ]
        if session:
            st = session.status()
            lines += [
                f"**voice** `{st['channel']}` ({st['guild']})",
                f"**state** {st['state']} | turns: {st['turns']} | uptime: {st['uptime_s']}s",
            ]
        else:
            lines.append("**voice** not connected")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    async def _cmd_say(self, interaction: discord.Interaction, text: str) -> None:
        session = self.sessions.get(interaction.guild_id)
        if not session:
            await interaction.response.send_message(
                "I'm not in a voice channel here. /join first.", ephemeral=True
            )
            return
        await interaction.response.send_message("Speaking.", ephemeral=True)
        asyncio.create_task(session.speak(text, "en"))

    async def _cmd_reset(self, interaction: discord.Interaction) -> None:
        session = self.sessions.get(interaction.guild_id)
        if session:
            session.history.clear()
        self.text_histories.pop(interaction.guild_id, None)
        await interaction.response.send_message(
            "Memory cleared. Fresh start.", ephemeral=True
        )

    # ---------------------------------------------------------------- voice

    async def start_session(self, guild: discord.Guild, channel) -> VoiceSession:
        session = VoiceSession(
            self.cfg, self, guild, channel, self.stt, self.tts, self.nim, self.registry
        )
        await session.start()
        self.sessions[guild.id] = session
        return session

    async def teardown_session(self, guild_id: int, reason: str = "") -> None:
        session = self.sessions.pop(guild_id, None)
        if session:
            log.info("tearing down session (guild=%s, %s)", guild_id, reason)
            try:
                await session.stop()
            except Exception:  # noqa: BLE001
                log.exception("session teardown error")
            # remember the call in the background; it must not delay leaving
            asyncio.create_task(self.memory.close_scene(guild_id), name="theo-memory-flush")

    async def on_voice_state_update(self, member, before, after) -> None:
        session = self.sessions.get(member.guild.id)
        if session is None:
            return
        if member.id == self.user.id:
            if after.channel is None:
                await self.teardown_session(member.guild.id, "bot disconnected")
            elif before.channel and after.channel.id != before.channel.id:
                await self.teardown_session(member.guild.id, "bot was moved")
            return
        if member.guild.id in self.sessions:
            self.hud.roster(member.guild.id, session.hud_roster())
        joined = (
            not member.bot
            and after.channel is not None
            and after.channel.id == session.channel.id
            and (before.channel is None or before.channel.id != after.channel.id)
        )
        if joined:
            hint = self.memory.greeting_hint(member, member.guild)
            if hint:
                asyncio.create_task(session.greet(member, hint), name="theo-greet")
        # auto-leave when nobody is left to talk to
        humans = [
            m
            for m, state in member.guild.voice_states.items()
            if not m.bot and state.channel and state.channel.id == session.channel.id
        ]
        if not humans:
            await self.teardown_session(member.guild.id, "channel empty")

    # ----------------------------------------------------------------- text

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user is None or message.author.id == self.user.id:
            return
        mentioned = self.user in (message.mentions or []) or message.guild is None
        if not mentioned:
            return
        content = re.sub(r"<@!?%d>" % self.user.id, " ", message.content).strip()
        if not content:
            return
        level = self.access.level_of(message.author, message.guild)
        if level == Level.BLOCKED:
            return
        log.info("text turn from %s (%s): %r", message.author, level.label, content[:120])
        try:
            reply = await self._run_text_turn(message, content, level)
        except Exception:  # noqa: BLE001
            log.exception("text turn failed")
            reply = "Something went wrong on my side. Try again in a moment."
        for chunk in _chunks(reply or "...", MAX_MESSAGE):
            await message.reply(chunk, mention_author=False)
        self.memory.observe(message.author, message.guild, content, reply or "", [message.author], dm=message.guild is None)
        session = self.sessions.get(message.guild.id) if message.guild else None
        if session is not None:  # a tool may have asked to leave / reset
            if session.leave_requested:
                try:
                    await session.speak("Okay, leaving now. Bye!", "en")
                except Exception:  # noqa: BLE001
                    log.exception("could not say goodbye")
            session.after_turn()

    async def _run_text_turn(self, message: discord.Message, content: str, level: Level) -> str:
        key = message.guild.id if message.guild else message.author.id
        history = self.text_histories.setdefault(
            key, ConversationHistory(self.cfg.history_max_messages)
        )
        session = self.sessions.get(key) if message.guild else None
        voice_channel = session.channel if session else None
        voice_members = []
        if session and session.channel:
            try:
                voice_members = [m for m in session.channel.members if not m.bot]
            except Exception:  # noqa: BLE001
                voice_members = []
        present = [message.author, *[m for m in voice_members if m.id != message.author.id]]
        history.set_system(
            prompts.text_prompt(
                speaker=message.author.display_name,
                username=message.author.name,
                level=level.label,
                now=clock.describe(self.cfg.timezone),
                memory=self.memory.context_for(
                    message.author, message.guild, present, content, private_ok=message.guild is None
                ),
                mood=prompts.mood_line(clock.now(self.cfg.timezone)),
                persona_extra=self.cfg.persona_extra,
            )
        )
        history.add("user", f"[{message.author.display_name}]: {content}")
        ctx = ToolContext(
            guild=message.guild,
            voice_channel=voice_channel,
            voice_members=voice_members,
            speaker=message.author,
            bot_user=self.user,
            text_channel=message.channel,
            bot=self,
            session=session,
            level=level,
            turn_id=message.id,
        )
        async with message.channel.typing():
            return await run_llm_turn(
                self.cfg,
                self.nim,
                self.registry,
                history,
                ctx,
                empty_reply="I came up blank on that one. Could you rephrase?",
                tangled_reply="Sorry, I got tangled up with my tools on that one.",
            )


def _chunks(text: str, limit: int) -> list[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text]
    out = []
    while text:
        split = text.rfind("\n", 0, limit)
        if split < limit // 2:
            split = limit
        out.append(text[:split].strip())
        text = text[split:].strip()
    return [c for c in out if c]
