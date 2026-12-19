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

from theo.config import Config
from theo.llm.client import NIMClient
from theo.llm.history import ConversationHistory
from theo.llm.tools import ToolContext, ToolRegistry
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

        text, language = await asyncio.to_thread(self.stt.transcribe, audio_f32)
        if not text:
            log.info("STT returned nothing for %.1fs of audio from %s", duration, member)
            return
        log.info("STT %s (lang=%s, %.1fs): %r", member.display_name, language, duration, text)

        if self._needs_wake_word() and not self.unlock.is_unlocked(member.id):
            if not self.wake.detect(text):
                log.info("no wake word in %r; ignoring", text)
                return
            self.unlock.unlock(member.id)
            prompt = self.wake.strip(text)
            if not prompt:
                await self.speak(ACKS.get(language or "en", "Yes?"), language)
                return
        else:
            self.unlock.unlock(member.id)  # refresh the window
            prompt = self.wake.strip(text) or text

        self.state = THINKING
        t0 = time.monotonic()
        turn = asyncio.ensure_future(self._run_turn(member, prompt, language))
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

        self.state = SPEAKING
        try:
            await self.speak(reply, language)
        finally:
            self._last_playback_end = time.monotonic()
            self.state = LISTENING

    def _needs_wake_word(self) -> bool:
        mode = self.cfg.wake_mode
        if mode == "always":
            return True
        if mode == "off":
            return False
        # auto: a 1:1 call needs no wake word, a busy channel does
        return len(self._human_members()) > 1

    # ------------------------------------------------------------------- LLM

    def _system_prompt(self, member, language) -> str:
        roster = ", ".join(m.display_name for m in self._human_members()) or "unknown"
        now = datetime.now().astimezone()
        return (
            "You are Theo, a friendly AI assistant participating in a Discord voice call.\n"
            "- You are speaking out loud: keep replies short and natural "
            "(1-3 spoken sentences, usually under 60 words), no markdown, no emojis, "
            "no lists or URLs unless explicitly asked.\n"
            f"- Mirror the language of the person you are speaking to "
            f"(currently detected: {language or 'unknown'}).\n"
            "- You have tools available; use them when useful, then answer from results.\n"
            "- Never invent facts. If you do not know, say so.\n"
            f"Current speaker: {member.display_name} (username: {member.name}).\n"
            f"People currently in the voice channel: {roster}.\n"
            f"Current time on the host: {now:%A, %Y-%m-%d %H:%M} ({now.tzname()}).\n"
        )

    async def _run_turn(self, member, prompt: str, language: str | None) -> str:
        self.history.set_system(self._system_prompt(member, language))
        self.history.add("user", f"[{member.display_name}]: {prompt}")

        ctx = ToolContext(
            guild=self.guild,
            voice_channel=self.channel,
            voice_members=self._human_members(),
            speaker=member,
            bot_user=self.bot.user,
        )
        tools = self.registry.schemas()

        for _iteration in range(self.cfg.nim_max_tool_iterations):
            response = await asyncio.to_thread(self.nim.chat, self.history.messages, tools)
            if response.reasoning:
                log.debug("model reasoning: %s", response.reasoning[:400])
            if response.tool_calls:
                self.history.add_raw(
                    {
                        "role": "assistant",
                        "content": response.content or "",
                        "tool_calls": [tc.to_api() for tc in response.tool_calls],
                    }
                )
                for tc in response.tool_calls:
                    result = await self.registry.execute(tc.name, tc.arguments, ctx)
                    self.history.add_raw(
                        {"role": "tool", "tool_call_id": tc.id, "content": result}
                    )
                continue
            content = response.text
            if content:
                self.history.add("assistant", content)
                return content
            return "I came up blank on that one, could you repeat it?"
        return "Sorry, I got tangled up with my tools on that one."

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
