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
from theo.hud.auth import HudAuth, Principal
from theo.hud.bus import HudBus
from theo.hud.server import HudServer
from theo.hud.texthud import TextHud
from theo.memory.manager import MemoryManager
from theo.llm.history import ConversationHistory
from theo.llm.loop import run_llm_turn
from theo.llm.tools import ToolContext, ToolRegistry, build_default_registry
from theo.life import LifeLoop
from theo.web import WebClient, WebError
from urllib.parse import urlparse
from theo.voice.session import VoiceSession
from theo.voice.stt import MoonshineSTT
from theo.computer.workspace import open_workspace
from theo.voice.router import TTSRouter, sniff_ext
from theo.voice.spoken import speakable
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
        self.hud = HudBus(cfg.desk_path)
        self.web = WebClient(cfg) if cfg.web_enabled else None
        self.hud_auth = HudAuth(legacy_token=cfg.hud_viewer_token)
        self.hud.on_say = self.hud_say
        self.hud.on_open = self.hud_open
        self.hud.on_admin = self.hud_admin
        self.text_hud = TextHud(self.hud)
        self.hud_server: HudServer | None = None
        self.stt = MoonshineSTT(cfg)
        self.voices = VoiceCatalog()
        self.tts = TTSRouter(cfg, self.voices)
        self._bg_tasks: set[asyncio.Task] = set()
        self._wire_pacer()
        self.workspace = (open_workspace(cfg.workspace_path, file_cap=cfg.workspace_file_cap, total_cap=cfg.workspace_total_cap)
                          if cfg.workspace_enabled else None)
        self._wire_computer()
        self.registry: ToolRegistry = build_default_registry()
        self.sessions: dict[int, VoiceSession] = {}
        self.text_histories: dict = {}
        self.life: LifeLoop | None = None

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
        self.hud_server = HudServer(self.hud, self.cfg.hud_host, self.cfg.hud_port, self.hud_auth)
        try:
            await self.hud_server.start()
        except OSError as exc:
            log.error("HUD could not start on %s:%s (%s)", self.cfg.hud_host, self.cfg.hud_port, exc)
            self.hud_server = None
            return
        if self.cfg.hud_host not in ("127.0.0.1", "localhost", "::1"):
            log.warning("HUD is reachable from the network (%s). Put it behind HTTPS (a reverse proxy): "
                        "the session cookie and the passport travel over it.", self.cfg.hud_host)
        self._install_debug_log()

    def hud_link(self, member, guild_id: int | None = None) -> str:
        """A one-time login link for ONE Discord user (valid for two minutes, works once)."""
        level = self.access.level_of(member, getattr(member, "guild", None) or self.get_guild(guild_id or 0))
        who = Principal(user_id=member.id, name=getattr(member, "display_name", None) or member.name, level=int(level),
                        level_label=level.label, guild_id=guild_id, is_admin=level >= Level.ADMIN)
        base = self.cfg.hud_public_url or f"http://{'localhost' if self.cfg.hud_host in ('0.0.0.0', '::') else self.cfg.hud_host}:{self.cfg.hud_port}"
        return f"{base}/login?p={self.hud_auth.mint(who)}"

    def _install_debug_log(self) -> None:
        """Mirror warnings/info from our own loggers into the admin console."""
        bus = self.hud

        class _H(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                try:
                    bus.debug("log", record.getMessage()[:300], level=record.levelname, logger=record.name)
                except Exception:  # noqa: BLE001
                    pass

        h = _H(level=logging.INFO)
        h.addFilter(lambda r: r.name.startswith("theo"))
        logging.getLogger("theo").addHandler(h)

    async def close(self) -> None:
        if self.life is not None:
            await self.life.stop()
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
            if note.startswith("ready") and self.tts._plan(self.cfg.stt_language, None)[0] != "phonon":
                log.warning("phonon is running but will NOT speak:\n%s", self.tts.explain())
        log.info("tts: %s", self.tts.status_line())
        if "ollama" in self.cfg.providers:
            note = await asyncio.to_thread(self.nim.providers["ollama"].probe)
            (log.info if note.startswith("ready") else log.warning)("ollama: %s", note)
        if not self._prepared:  # on_ready also fires after reconnects
            self._prepared = True
            self.memory.start()
            await self._start_hud()
            self._start_life()
            log.info("memory: %s", self.memory.store.stats() if self.cfg.memory_enabled else "disabled")
            await self._prepare_all()
        log.info(
            "tools: %s | wake words: %s | unlock window: %ss",
            ", ".join(self.registry.names()),
            ", ".join(self.cfg.wake_words),
            self.cfg.unlock_seconds,
        )


    # ------------------------------------------------------------- her own life

    def _start_life(self) -> None:
        try:
            self.life = LifeLoop(self)
        except Exception:  # noqa: BLE001 - a broken life database must not stop the bot
            log.exception("could not start her free-time loop")
            return
        self.life.start()
        self._bg_tasks.add(asyncio.create_task(self._pacer_telemetry(), name="theo-pacer-telemetry"))
        log.info("free time: %s", self.life.status())

    def self_model(self) -> str:
        """True facts about how Theo is built right now, so she can answer questions about herself."""
        c = self.cfg
        llm = ", ".join(self.nim.order()) or "none"
        tools = ", ".join(self.registry.names())
        return (
            f"- You are Theo, an AI running as a Discord bot. Your main language model is {c.nim_model} "
            f"(providers in order: {llm}; a smaller local fallback takes over if the main one fails).\n"
            f"- You hear with {c.stt_model} speech recognition; Discord does the voice activity detection.\n"
            f"- You speak with: {self.tts.status_line()}.\n"
            f"- You have a screen (the HUD, a desk of windows people can see) and "
            f"{'free internet search and page reading' if self.web else 'no internet right now'}.\n"
            f"- You remember people across conversations (memory {'on' if c.memory_enabled else 'off'}).\n"
            f"- When nobody is talking to you, you have free time of your own "
            f"({'on' if self.life and self.life.enabled else 'off'}), with a journal.\n"
            f"- Your tools: {tools}."
        )

    def inner_life(self, context: str = "") -> str:
        return self.life.inner_block(context) if self.life else ""

    def greeting_inner(self) -> str:
        return self.life.greeting_inner() if self.life else ""

    def _wire_computer(self) -> None:
        """Give the HUD her computer and the pacer, and refresh bound windows when files change (from any thread)."""
        self.hud.workspace = self.workspace
        self.hud.pacer = getattr(self.nim, "pacer", None)
        if self.workspace is not None:
            def changed(event: str, path: str, extra: str) -> None:
                loop = getattr(self, "loop", None)
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(self.hud.files_changed, event, path, extra)
                else:
                    self.hud.files_changed(event, path, extra)
            self.workspace.on_change.append(changed)
            self.hud.files_changed("write", "*")  # windows restored from last time show the file as it is now

    async def _pacer_telemetry(self) -> None:
        while True:
            await asyncio.sleep(2.0)
            try:
                self.hud.pacer_stats()
            except Exception:  # noqa: BLE001
                log.exception("pacer telemetry failed")

    def _wire_pacer(self) -> None:
        """Let the pacer tell the HUD when it is making her wait (called from worker threads)."""
        pacer = getattr(self.nim, "pacer", None)
        if pacer is None:
            return

        def notify(text: str) -> None:
            loop = getattr(self, "loop", None)
            try:
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(self.hud.toast, text, "warn", "", 3500)
            except Exception:  # noqa: BLE001
                pass
        pacer.notify = notify

    # ----------------------------------------------------------- HUD input

    def _hud_member(self, who):
        """The Discord member behind a logged-in HUD session (None if they are not in a server we share)."""
        if who is None or not who.user_id:
            return None, None
        guilds = [self.get_guild(who.guild_id)] if who.guild_id else list(self.guilds)
        for guild in filter(None, guilds):
            m = guild.get_member(who.user_id)
            if m is not None:
                return m, guild
        return None, None

    async def hud_say(self, text: str, who: Principal | None = None) -> None:
        """A line typed (or a button pressed) on the HUD, from a logged-in Discord user, at their own access level."""
        text = (text or "").strip()[:500]
        if not text:
            return
        member, guild = self._hud_member(who)
        if member is None:
            gid = who.guild_id if who and who.guild_id else (self.guilds[0].id if self.guilds else 0)
            self.hud.line(gid, "Theo", "I can't match this screen to a Discord member in a server I'm in, "
                          "so I can't take instructions from it. Open it with /hud link.", role="theo")
            return
        if self.life is not None:
            self.life.touch()
        session = self.sessions.get(guild.id)
        if session is not None and getattr(session, "voice", None) is not None:
            session.inject_text(member, text)  # same path as speech; it shows the line itself
            return
        self.hud.line(guild.id, member.display_name, text, role="user")
        self.hud.debug("stt", "typed on the HUD", who=member.display_name, text=text)
        try:
            reply = await self._run_hud_turn(member, guild, text)
        except Exception:  # noqa: BLE001
            log.exception("HUD turn failed")
            reply = "Something went wrong on my side. Try again in a moment."
        self.hud.line(guild.id, "Theo", reply or "...", role="theo", speaks=bool(reply and self.cfg.hud_voice))
        self.memory.observe(member, guild, text, reply or "", [member])
        if reply and self.cfg.hud_voice:
            task = asyncio.create_task(self.hud_speak(guild.id, reply), name="theo-hud-speak")
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

    @staticmethod
    def spoken_excerpt(reply: str, limit: int = 420) -> str:
        """The part of a written reply worth saying aloud: clean text, whole sentences, not an essay."""
        t = re.sub(r"\s+", " ", speakable(reply)).strip()
        if len(t) <= limit:
            return t
        cut = t[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        return cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "."

    async def hud_speak(self, guild_id: int, reply: str) -> None:
        """Say a HUD reply through the browser; if no engine answers, the words still light up at reading pace."""
        text = self.spoken_excerpt(reply)
        if not text:
            return
        audio, mime = None, "audio/mpeg"
        try:
            audio = await self.tts.synthesize(text, self.cfg.stt_language) or None
            if audio:
                mime = "audio/wav" if sniff_ext(audio) == ".wav" else "audio/mpeg"
        except Exception as exc:  # noqa: BLE001 - voice is a bonus; the text is already on screen
            log.warning("HUD voice failed: %r", exc)
        self.hud.speak(guild_id, text, audio, mime)

    async def _run_hud_turn(self, member, guild, text: str) -> str:
        history = self.text_histories.setdefault(f"hud{guild.id}", ConversationHistory(self.cfg.history_max_messages))
        level = self.access.level_of(member, guild)  # the session is tied to this real person
        history.set_system(prompts.text_prompt(
            speaker=member.display_name, username=member.name, level=level.label,
            now=clock.describe(self.cfg.timezone),
            memory=self.memory.context_for(member, guild, [member], text, private_ok=False),
            mood=prompts.mood_line(clock.now(self.cfg.timezone)), persona_extra=self.cfg.persona_extra,
            self_model=self.self_model(), inner=self.inner_life(), hud=True,
        ))
        history.add("user", f"[{member.display_name}]: {text}")
        ctx = ToolContext(guild=guild, voice_members=[member], speaker=member, bot_user=self.user,
                          bot=self, level=level, turn_id=int(asyncio.get_running_loop().time() * 1000))
        return await run_llm_turn(self.cfg, self.nim, self.registry, history, ctx,
                                  empty_reply="I came up blank on that one. Could you rephrase?",
                                  tangled_reply="Sorry, I got tangled up with my tools on that one.")

    async def hud_admin(self, action: str, who: Principal | None = None) -> None:
        """Admin buttons in the HUD's debug console. The server already checked the session is an admin."""
        log.info("HUD admin action %s by %s", action, getattr(who, "name", "?"))
        if action == "life_pause":
            self.settings.set(life_enabled=False)
            if self.life:
                self.life.touch()
                self.life.publish()
        elif action == "life_resume":
            self.settings.set(life_enabled=True)
            if self.life:
                self.life.paused = False
                self.life.publish()
        elif action == "life_now" and self.life:
            await self.life.step(force=True)
        elif action == "clear_desk":
            self.hud.close_windows("all")
        elif action == "reset_chat":
            self.text_histories.clear()
            for s in self.sessions.values():
                s.request_reset()
        elif action == "reload_tts":
            note = await self.tts.probe()
            self.hud.toast(f"Phonon: {note}", "info")
        elif action == "revoke_all":
            n = self.hud_auth.revoke()
            self.hud.toast(f"Logged out {n} HUD session(s).", "warn")
        self.hud.debug("admin", action, by=getattr(who, "name", "?"))

    async def hud_open(self, url: str, who: Principal | None = None) -> None:
        """The /open box on the HUD: read the page and put it on the desk."""
        if self.web is None:
            return
        url = (url or "").strip()[:2000]
        if "://" not in url:
            url = "https://" + url
        try:
            page = await asyncio.to_thread(self.web.fetch, url)
        except WebError as exc:
            self.hud.window("text", "Could not open page", f"{url}\n\n{exc}", key="page")
            return
        self.hud.window("page", (page.title or urlparse(url).hostname or "Web page")[:60], data=page.to_window(), key="page")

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
        if self.life is not None:
            self.life.touch()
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
                self_model=self.self_model(),
                inner=self.inner_life(),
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
