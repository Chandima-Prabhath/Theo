"""VoiceSession: the per-guild brain that ties the whole pipeline together.

    reader thread (discord-ext-voice-recv)
        TheoSink.write -> VAD -> run_coroutine_threadsafe(...)
                                         |
                                         v
    asyncio worker:  queue -> STT -> wake/unlock -> LLM(+tools loop) -> TTS -> play

Barge-in: the sink signals mid-playback speech, we stop playback, and the
interrupting utterance is processed when it completes.
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from datetime import datetime
from typing import TYPE_CHECKING

import discord
from discord.ext import voice_recv

from theo.access import Level
from theo.config import Config
from theo.llm.client import NIMClient
from theo.llm.history import ConversationHistory
from theo.llm.loop import SILENT_TOKEN, is_silent, run_llm_turn
from theo.llm.tools import ToolContext, ToolRegistry
from theo.voice.awareness import Addressing, RoomTracker, classify
from theo.voice.dave import harden_decoder, install_dave_decrypt
from theo.voice.receiver import TheoSink
from theo.voice.stt import MoonshineSTT
from theo.voice.tts import EdgeTTS
from theo.voice.wakeword import UnlockWindows, WakeWordDetector

if TYPE_CHECKING:
    from theo.bot import TheoBot

log = logging.getLogger("theo.voice.session")

CONNECT_ATTEMPTS = 3
CONNECT_TIMEOUT = 20.0

IDLE = "idle"
LISTENING = "listening"
THINKING = "thinking"
SPEAKING = "speaking"

# spoken when the model is slow, so the call never goes silent
FILLERS = {"en": "One moment."}

# tiny attention-acks for a bare wake word, localized for common languages
ACKS = {
    "en": "Yes?",
    "si": "ආයුබෝවන්?",
    "ta": "வணக்கம்?",
    "zh": "嗯？",
    "hi": "हाँ?",
    "ja": "はい？",
    "ko": "네?",
    "de": "Ja?",
    "fr": "Oui ?",
    "es": "¿Sí?",
    "ru": "Да?",
}


class VoiceSession:
    """One running voice conversation in one guild."""

    def __init__(
        self,
        cfg: Config,
        bot: "TheoBot",
        guild: discord.Guild,
        channel: discord.VoiceChannel,
        stt: MoonshineSTT,
        tts: EdgeTTS,
        nim: NIMClient,
        registry: ToolRegistry,
    ) -> None:
        self.cfg = cfg
        self.bot = bot
        self.guild = guild
        self.channel = channel
        self.stt = stt
        self.tts = tts
        self.nim = nim
        self.registry = registry

        self.state = IDLE
        self.voice: voice_recv.VoiceRecvClient | None = None
        self.sink: TheoSink | None = None
        self.history = ConversationHistory(cfg.history_max_messages)
        self.wake = WakeWordDetector(cfg.wake_words, cfg.wake_word_variants)
        self.unlock = UnlockWindows(cfg.unlock_seconds)
        self.tracker = RoomTracker(cfg.room_context_s, cfg.follow_up_s)
        self._leave_requested = False
        self._reset_requested = False

        self._queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._worker_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_playback_end = 0.0
        self._speaking = False
        self.started_at = time.time()

    # ------------------------------------------------------------- lifecycle

    async def _connect(self) -> voice_recv.VoiceRecvClient:
        """Connect with retries. Discord's UDP IP-discovery step occasionally
        times out on the first try (seen on home ADSL links); a clean retry
        normally succeeds. Each failed attempt must drop its half-open client or
        the next connect() raises "Already connected to a voice channel"."""
        last_exc: BaseException | None = None
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            stale = self.guild.voice_client
            if stale is not None:
                try:
                    await stale.disconnect(force=True)
                except Exception:  # noqa: BLE001
                    log.debug("stale voice client cleanup failed", exc_info=True)
            try:
                vc = await self.channel.connect(
                    cls=voice_recv.VoiceRecvClient,
                    reconnect=True,
                    self_deaf=False,  # must be undeafened to receive audio
                    timeout=CONNECT_TIMEOUT,
                )
            except (asyncio.TimeoutError, discord.ClientException, OSError) as exc:
                last_exc = exc
                log.warning(
                    "voice connect attempt %d/%d failed: %r", attempt, CONNECT_ATTEMPTS, exc
                )
                await asyncio.sleep(1.5 * attempt)
                continue
            # connect() only returns once the handshake finished; no extra wait
            # is needed (VoiceClient.wait_until_connected is a blocking sync call).
            return vc
        raise ConnectionError(
            f"could not establish a voice connection after {CONNECT_ATTEMPTS} attempts "
            "(outbound UDP to Discord blocked? try another network/VPN)"
        ) from last_exc

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            self.voice = await self._connect()
            self._attach_sink()
            self._worker_task = asyncio.create_task(
                self._worker(), name=f"theo-session-{self.guild.id}"
            )
            self._watchdog_task = asyncio.create_task(
                self._watchdog(), name=f"theo-watchdog-{self.guild.id}"
            )
        except BaseException:
            await self.stop()  # never leave a half-started voice client behind
            raise
        self.state = LISTENING
        log.info("session started: guild=%s channel=%s", self.guild, self.channel)

    def _attach_sink(self) -> None:
        self.sink = TheoSink(
            self.cfg,
            self.bot.user.id,
            self._loop,
            self._on_utterance,
            self._on_barge_in,
        )
        harden_decoder()
        self.voice.listen(self.sink)
        install_dave_decrypt(self.voice)

    async def _watchdog(self) -> None:
        """Restart the receiver if it dies (e.g. after a voice reconnect or a
        fatal error in the packet router) instead of silently going deaf."""
        while True:
            await asyncio.sleep(3)
            voice = self.voice
            if voice is None or not voice.is_connected() or voice.is_listening():
                continue
            log.warning("voice receiver stopped; restarting it")
            try:
                self._attach_sink()
            except Exception:  # noqa: BLE001
                log.exception("could not restart the voice receiver")

    async def stop(self) -> None:
        if self._watchdog_task:
            self._watchdog_task.cancel()
            self._watchdog_task = None
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await asyncio.shield(asyncio.wait_for(self._worker_task, timeout=5))
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            self._worker_task = None
        if self.voice:
            if self.voice.is_listening():
                self.voice.stop_listening()
            await self.voice.disconnect(force=True)
            self.voice = None
        self.state = IDLE
        log.info("session stopped: guild=%s", self.guild)

    # --------------------------------------------- requests made by LLM tools

    @property
    def leave_requested(self) -> bool:
        return self._leave_requested

    def request_leave(self) -> None:
        """Disconnect once the current reply has been spoken."""
        self._leave_requested = True

    def request_reset(self) -> None:
        """Clear memory once the current reply has been spoken."""
        self._reset_requested = True

    def after_turn(self) -> None:
        """Apply what tools asked for during the turn (never from inside the worker task)."""
        if self._reset_requested:
            self._reset_requested = False
            self.history.clear()
            self.tracker.clear()
        if self._leave_requested:
            self._leave_requested = False
            asyncio.create_task(
                self.bot.teardown_session(self.guild.id, "asked to leave"), name="theo-leave"
            )

    def status(self) -> dict:
        return {
            "state": self.state,
            "channel": str(self.channel),
            "guild": str(self.guild),
            "turns": self.history.turn_count,
            "unlocked": self.unlock.unlocked_ids(),
            "uptime_s": round(time.time() - self.started_at),
        }

    # ------------------------------------------------- callbacks from sink

    async def _on_utterance(self, member, audio_f32) -> None:
        try:
            self._queue.put_nowait((member, audio_f32, time.monotonic()))
        except asyncio.QueueFull:
            log.warning("utterance queue full; dropping audio from %s", member)

    async def _on_barge_in(self, member) -> None:
        if not self._speaking or self.voice is None or not self.voice.is_playing():
            return
        log.info("barge-in: stopping playback for %s", member)
        try:
            self.voice.stop_playing()
        except Exception:  # noqa: BLE001
            log.exception("failed to stop playback during barge-in")

    # ---------------------------------------------------------------- worker

    async def _worker(self) -> None:
        while True:
            member, audio, queued_at = await self._queue.get()
            try:
                if time.monotonic() - queued_at > self.cfg.stale_utterance_s:
                    log.info("dropping stale utterance from %s", member)
                    continue
                await asyncio.wait_for(
                    self._handle_utterance(member, audio), timeout=self.cfg.turn_timeout_s
                )
            except asyncio.TimeoutError:
                log.error("turn exceeded %.0fs; abandoning it", self.cfg.turn_timeout_s)
                self.state = LISTENING
                if self.voice and self.voice.is_playing():
                    self.voice.stop_playing()
            except Exception:  # noqa: BLE001
                log.exception("utterance handling failed")
            finally:
                self._queue.task_done()

    async def _handle_utterance(self, member, audio_f32) -> None:
        duration = audio_f32.size / 16000.0
        # echo guard: short blips right after our own playback are mic echo
        guard_active = (time.monotonic() - self._last_playback_end) * 1000 < self.cfg.echo_guard_ms
        if guard_active and duration < 1.0:
            log.debug("dropped echo-guard blip (%.2fs)", duration)
            return

        level = self.bot.access.level_of(member, self.guild)
        if level == Level.BLOCKED:  # ignored before spending any CPU on them
            log.debug("ignoring blocked user %s", member)
            return

        text, language = await asyncio.to_thread(self.stt.transcribe, audio_f32)
        if not text:
            log.info("STT returned nothing for %.1fs of audio from %s", duration, member)
            return
        log.info("STT %s (lang=%s, %.1fs): %r", member.display_name, language, duration, text)

        humans = self._human_members()
        addressing = classify(
            text,
            member,
            [m for m in humans if m.id != member.id],
            wake_hit=self.wake.detect(text),
            unlocked=self.unlock.is_unlocked(member.id),
            needs_wake=self._needs_wake_word(),
            tracker=self.tracker,
        )
        if not addressing.answer:
            self.tracker.record(member, text, to_theo=False)
            log.info("not for me (%s): %r", addressing.value, text)
            return

        line = self.tracker.record(member, text, to_theo=addressing is not Addressing.AMBIGUOUS)
        if addressing is Addressing.DIRECT:
            self.unlock.unlock(member.id)
            prompt = self.wake.strip(text)
            if not prompt:
                await self.speak(ACKS.get(language or "en", "Yes?"), language)
                self.tracker.mark_answered(member.id)
                return
        else:
            prompt = self.wake.strip(text) or text

        self.state = THINKING
        t0 = time.monotonic()
        turn = asyncio.ensure_future(self._run_turn(member, prompt, language, level, addressing))
        try:
            filler = FILLERS.get(language or "en")
            if filler and self.cfg.filler_after_s > 0:
                done, _ = await asyncio.wait({turn}, timeout=self.cfg.filler_after_s)
                if not done:
                    try:
                        await self.speak(filler, language)
                    except Exception:  # noqa: BLE001
                        log.exception("could not speak the filler")
            reply = await turn
        except Exception:  # noqa: BLE001
            log.exception("turn failed")
            reply = "Sorry, my brain glitched on that one. Say that again?"
        finally:
            if not turn.done():
                turn.cancel()
        if not reply:
            reply = "Mm, I did not have anything to add there."
        log.info("LLM reply (%.1fs): %r", time.monotonic() - t0, reply)

        if is_silent(reply):  # the model decided this was not meant for it
            log.info("staying silent: %r was not for me", text)
            if line is not None:
                line.to_theo = False
            self.state = LISTENING
            return

        self.unlock.unlock(member.id)  # only a real answer keeps the window open
        self.state = SPEAKING
        try:
            await self.speak(reply, language)
        finally:
            self._last_playback_end = time.monotonic()
            self.state = LISTENING
            self.tracker.mark_answered(member.id)
            self.after_turn()

    def _needs_wake_word(self) -> bool:
        mode = self.cfg.wake_mode
        if mode == "always":
            return True
        if mode == "off":
            return False
        # auto: a 1:1 call needs no wake word, a busy channel does
        return len(self._human_members()) > 1

    # ------------------------------------------------------------------- LLM

    def _system_prompt(self, member, language, level: Level, addressing: Addressing) -> str:
        humans = self._human_members()
        roster = ", ".join(
            f"{m.display_name} ({self.bot.access.level_of(m, self.guild).label})" for m in humans
        ) or "unknown"
        now = datetime.now().astimezone()
        parts = [
            "You are Theo, a friendly AI assistant participating in a Discord voice call.\n"
            "- You are speaking out loud: keep replies short and natural "
            "(1-3 spoken sentences, usually under 60 words), no markdown, no emojis, "
            "no lists or URLs unless explicitly asked.\n"
            f"- Mirror the language of the person you are speaking to "
            f"(currently detected: {language or 'unknown'}).\n"
            "- You have tools available; use them when useful, then answer from results. "
            "If a tool says PERMISSION DENIED, explain kindly what level is needed.\n"
            "- Never invent facts. If you do not know, say so.\n"
            f"Current speaker: {member.display_name} (username: {member.name}, "
            f"access level: {level.label}).\n"
            f"People in the voice channel (access level): {roster}.\n"
            f"Current time on the host: {now:%A, %Y-%m-%d %H:%M} ({now.tzname()}).\n"
        ]
        if len(humans) > 1:
            parts.append(
                "- Several people share this call and often talk to each other. "
                "Address the current speaker by name when it helps, and never mix up who said what.\n"
            )
            ctx_lines = self.tracker.format_context(exclude_last_of=member.id)
            if ctx_lines:
                parts.append(
                    "Recent chatter in the room (some of it was NOT meant for you; use it only "
                    "as background and never repeat private remarks):\n" + ctx_lines + "\n"
                )
        if addressing is Addressing.AMBIGUOUS:
            parts.append(
                f"- It is unclear whether {member.display_name} is talking to you or to someone "
                f"else in the channel. If the remark was clearly NOT meant for you, reply with "
                f"exactly {SILENT_TOKEN} and nothing else. If it could reasonably be for you "
                "(a question to the room, a request, a follow-up), answer it.\n"
            )
        return "".join(parts)

    async def _run_turn(
        self, member, prompt: str, language: str | None, level: Level, addressing: Addressing
    ) -> str:
        self.history.set_system(self._system_prompt(member, language, level, addressing))
        checkpoint = self.history.checkpoint()
        self.history.add("user", f"[{member.display_name}]: {prompt}")

        ctx = ToolContext(
            guild=self.guild,
            voice_channel=self.channel,
            voice_members=self._human_members(),
            speaker=member,
            bot_user=self.bot.user,
            bot=self.bot,
            session=self,
            level=level,
        )
        reply = await run_llm_turn(
            self.cfg,
            self.nim,
            self.registry,
            self.history,
            ctx,
            empty_reply="I came up blank on that one, could you repeat it?",
            tangled_reply="Sorry, I got tangled up with my tools on that one.",
        )
        if is_silent(reply):
            self.history.rollback(checkpoint)  # leave no trace of a remark that was not for us
        return reply

    # ------------------------------------------------------------------- TTS

    async def speak(self, text: str, language: str | None = None) -> None:
        if not self.voice:
            return
        t0 = time.monotonic()
        mp3 = await self.tts.synthesize(text, language)
        if not mp3:
            log.warning("TTS produced no audio for %r", text[:60])
            return
        log.info("TTS ready (%.1fs, %d KB)", time.monotonic() - t0, len(mp3) // 1024)
        fd, path = tempfile.mkstemp(suffix=".mp3", prefix="theo_")
        os.close(fd)
        try:
            with open(path, "wb") as f:
                f.write(mp3)
            if self.voice.is_playing():
                self.voice.stop_playing()
            if self.sink:
                self.sink.reset_barge_in()
            source = discord.FFmpegPCMAudio(path, options="-loglevel error")
            done = asyncio.Event()

            def _after(error):
                if error:
                    log.warning("playback finished with error: %s", error)
                if self._loop:
                    self._loop.call_soon_threadsafe(done.set)

            self._speaking = True
            try:
                self.voice.play(source, after=_after)
                timeout = min(300.0, 8.0 + len(text) * 0.08)
                try:
                    await asyncio.wait_for(done.wait(), timeout=timeout + 30)
                except asyncio.TimeoutError:
                    log.warning("playback exceeded %.0fs; forcing stop", timeout)
                    self.voice.stop_playing()
            finally:
                self._speaking = False
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    # ------------------------------------------------------------------ misc

    def _human_members(self) -> list[discord.Member]:
        try:
            return [m for m in self.channel.members if not m.bot]
        except Exception:  # noqa: BLE001
            return []
