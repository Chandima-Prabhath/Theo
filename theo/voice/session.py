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
import collections
import logging
import os
import tempfile
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import voice_recv

from theo.access import Level
from theo.config import Config
from theo import clock
from theo.llm import prompts
from theo.llm.failover import FailoverLLM
from theo.llm.history import ConversationHistory
from theo.llm.loop import SILENT_TOKEN, is_silent, run_llm_turn
from theo.llm.tools import ToolContext, ToolRegistry
from theo.voice.chunking import split_for_speech
from theo.voice.spoken import opener_of, speakable, voice_shape
from theo.voice.router import sniff_ext, wav_filters
from theo.voice.awareness import Addressing, RoomTracker, classify
from theo.voice.dave import harden_decoder, install_dave_decrypt
from theo.voice.receiver import TheoSink
from theo.voice.stt import MoonshineSTT
from theo.voice.transcript import clean, is_noise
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
        nim: FailoverLLM,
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

        self._state = IDLE
        self.voice: voice_recv.VoiceRecvClient | None = None
        self.sink: TheoSink | None = None
        self.history = ConversationHistory(cfg.history_max_messages)
        self.wake = WakeWordDetector(cfg.wake_words, cfg.wake_word_variants)
        self.unlock = UnlockWindows(cfg.unlock_seconds)
        self.tracker = RoomTracker(cfg.room_context_s, cfg.follow_up_s)
        self._leave_requested = False
        self._reset_requested = False
        self._interrupted = False
        self._turn = 0

        self._queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._worker_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_playback_end = 0.0
        self._last_heard = time.monotonic()
        self._openers: collections.deque = collections.deque(maxlen=4)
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
        if self.hud is not None:
            self.hud.session_started(self.guild.id, str(self.channel), self.hud_roster())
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
        if self.hud is not None:
            self.hud.session_ended(self.guild.id)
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

    # ---- HUD ----

    @property
    def hud(self):
        return getattr(self.bot, "hud", None)

    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        self._state = value
        if self.hud is not None:
            self.hud.state(self.guild.id, value)

    def hud_roster(self) -> list[dict]:
        return [{"id": m.id, "name": m.display_name, "bot": False} for m in self._human_members()] + \
               [{"id": 0, "name": "Theo", "bot": True}]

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

    def inject_text(self, member, text: str) -> None:
        """A line typed on the HUD: handled like speech that was clearly meant for Theo (no wake word, no STT)."""
        self._last_heard = time.monotonic()
        try:
            self._queue.put_nowait((member, text, time.monotonic()))
        except asyncio.QueueFull:
            log.warning("utterance queue full; dropping typed text from %s", member)

    def quiet_for(self) -> float:
        """Seconds since anyone last said anything in the call."""
        return time.monotonic() - self._last_heard

    def is_free(self) -> bool:
        """True when nothing is going on that Theo should not interrupt."""
        return (self.state == LISTENING and not self._speaking and self._queue.empty()
                and self.voice is not None)

    async def say_unprompted(self, text: str, language: str | None = None) -> bool:
        """Speak without being asked (a thought from Theo's free time). False if the moment is not free."""
        if not self.is_free():
            return False
        self.state = SPEAKING
        try:
            self.history.add("assistant", text)
            if self.hud is not None:
                self.hud.line(self.guild.id, "Theo", text, role="theo")
            await self.speak(text, language or self.cfg.stt_language)
        finally:
            self._last_playback_end = time.monotonic()
            self.state = LISTENING
        return True

    async def _on_utterance(self, member, audio_f32) -> None:
        self._last_heard = time.monotonic()
        try:
            self._queue.put_nowait((member, audio_f32, time.monotonic()))
        except asyncio.QueueFull:
            log.warning("utterance queue full; dropping audio from %s", member)

    async def _on_barge_in(self, member) -> None:
        if not self._speaking or self.voice is None or not self.voice.is_playing():
            return
        log.info("barge-in: stopping playback for %s", member)
        self._interrupted = True  # also drop the sentences that are still queued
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
        typed = isinstance(audio_f32, str)  # a line typed on the HUD instead of audio
        duration = 0.0 if typed else audio_f32.size / 16000.0
        # echo guard: short blips right after our own playback are mic echo
        guard_active = (time.monotonic() - self._last_playback_end) * 1000 < self.cfg.echo_guard_ms
        if guard_active and duration < 1.0 and not typed:
            log.debug("dropped echo-guard blip (%.2fs)", duration)
            return

        level = self.bot.access.level_of(member, self.guild)
        if level == Level.BLOCKED:  # ignored before spending any CPU on them
            log.debug("ignoring blocked user %s", member)
            return

        if typed:
            # a typed HUD line comes from a logged-in Discord user (passport login), so it keeps their own level
            text, language = audio_f32, self.cfg.stt_language
        else:
            text, language = await asyncio.to_thread(self.stt.transcribe, audio_f32)
        if not text:
            log.info("STT returned nothing for %.1fs of audio from %s", duration, member)
            return
        log.info("STT %s (lang=%s, %.1fs): %r", member.display_name, language, duration, text)
        if is_noise(text):
            log.info("only filler heard; ignoring")
            return
        text = clean(text) or text

        humans = self._human_members()
        addressing = classify(
            text,
            member,
            [m for m in humans if m.id != member.id],
            wake_hit=True if typed else self.wake.detect(text),
            unlocked=self.unlock.is_unlocked(member.id),
            needs_wake=self._needs_wake_word(),
            tracker=self.tracker,
        )
        if not addressing.answer:
            self.tracker.record(member, text, to_theo=False)
            log.info("not for me (%s): %r", addressing.value, text)
            return

        life = getattr(self.bot, "life", None)
        if life is not None and addressing is not Addressing.AMBIGUOUS:
            life.touch()  # someone is here: free time pauses, her social need is met
        line = self.tracker.record(member, text, to_theo=addressing is not Addressing.AMBIGUOUS)
        if self.hud is not None:
            self.hud.debug("stt", text[:160], who=member.display_name, language=language, level=level.label,
                           addressing=getattr(addressing, "name", str(addressing)), typed=typed)
        if self.hud is not None and addressing is not Addressing.AMBIGUOUS:
            self.hud.line(self.guild.id, member.display_name, text)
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
        if not is_silent(reply):
            shaped = voice_shape(reply, prompt, tuple(self._openers))
            if shaped != reply:
                log.info("shaped for speech: %r", shaped)
                reply = shaped

        if is_silent(reply):  # the model decided this was not meant for it
            log.info("staying silent: %r was not for me", text)
            if line is not None:
                line.to_theo = False
            self.state = LISTENING
            return

        if self.hud is not None:
            if addressing is Addressing.AMBIGUOUS:  # now we know it was for us
                self.hud.line(self.guild.id, member.display_name, text)
            self.hud.line(self.guild.id, "Theo", reply, role="theo")
            self.hud.stats(self.guild.id, llm=getattr(self.nim, "active", None),
                           tts=getattr(self.tts, "last_engine", None), reply=f"{time.monotonic() - t0:.1f}s")
        self._openers.append(opener_of(reply))
        life = getattr(self.bot, "life", None)
        if life is not None:
            try:
                life.note_gap(prompt, reply)
                life.note_topic(prompt, reply)
            except Exception:  # noqa: BLE001
                log.exception("could not note the turn for free time")
        self.unlock.unlock(member.id)  # only a real answer keeps the window open
        self.bot.memory.observe(member, self.guild, prompt, reply, self._human_members())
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

    def _system_prompt(self, member, language, level: Level, addressing: Addressing, query: str = "") -> str:
        humans = self._human_members()
        memory = self.bot.memory.context_for(
            member, self.guild, humans, query, private_ok=len(humans) <= 1
        )
        roster = ", ".join(
            f"{m.display_name} ({self.bot.access.level_of(m, self.guild).label})" for m in humans
        ) or "unknown"
        return prompts.voice_prompt(
            speaker=member.display_name,
            username=member.name,
            level=level.label,
            language=language,
            roster=roster,
            now=clock.describe(self.cfg.timezone),
            multi=len(humans) > 1,
            room_context=self.tracker.format_context(exclude_last_of=member.id) if len(humans) > 1 else "",
            ambiguous=addressing is Addressing.AMBIGUOUS,
            silent_token=SILENT_TOKEN,
            memory=memory,
            mood=prompts.mood_line(clock.now(self.cfg.timezone)),
            persona_extra=self.cfg.persona_extra,
            self_model=self._bot_text("self_model"),
            inner=self._bot_text("inner_life", query),
            avoid=", ".join(dict.fromkeys(o for o in self._openers if o)),
        )

    def _bot_text(self, name: str, *args) -> str:
        """Text the bot builds about Theo herself (setup, inner life); empty if the bot has none."""
        fn = getattr(self.bot, name, None)
        try:
            return fn(*args) if callable(fn) else ""
        except Exception:  # noqa: BLE001 - a prompt detail must never break a turn
            log.exception("could not build %s", name)
            return ""

    def _next_turn(self) -> int:
        self._turn += 1
        return self._turn

    async def _run_turn(
        self, member, prompt: str, language: str | None, level: Level, addressing: Addressing
    ) -> str:
        self.history.set_system(self._system_prompt(member, language, level, addressing, prompt))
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
            turn_id=self._next_turn(),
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

    async def greet(self, member, hint: str) -> None:
        """Say a short hello to someone who just joined, using what Theo remembers about them."""
        await asyncio.sleep(1.5)  # let their audio connect first
        if self.state != LISTENING or self._speaking or self.voice is None:
            return
        messages = [
            {"role": "system", "content": prompts.greeting_prompt(
                hint=hint, now=clock.describe(self.cfg.timezone), persona_extra=self.cfg.persona_extra,
                inner=self._bot_text("greeting_inner"))},
            {"role": "user", "content": f"({member.display_name} joined the call. Say hello.)"},
        ]
        try:
            response = await asyncio.to_thread(
                self.nim.chat, messages, None, stream=False, temperature=0.8, max_tokens=90, attempts=1)
        except Exception:  # noqa: BLE001
            log.warning("could not write a greeting", exc_info=True)
            return
        text = response.text
        if not text or is_silent(text) or self.state != LISTENING:
            return
        log.info("greeting %s: %r", member.display_name, text)
        self.history.add("assistant", text)
        await self.speak(text, self.cfg.stt_language)
        self._last_playback_end = time.monotonic()

    # ------------------------------------------------------------------- TTS

    async def speak(self, text: str, language: str | None = None) -> None:
        """Speak ``text`` as plain spoken English.

        Cleaned up for speech, cut into short chunks, and spoken with ONE engine for the whole
        reply. The next chunk is already being made while the current one plays (at most one
        ahead, so a small TTS server is never flooded), and Phonon audio starts playing from
        its first bytes. Only if an engine fails outright does the rest move to the next one.
        """
        if not self.voice:
            return
        text = speakable(text)
        chunks = split_for_speech(text)
        if not chunks:
            return
        t0 = time.monotonic()
        self._interrupted = False
        engines = self.tts.plan_reply(language)
        engine = engines[0]
        pending: dict[int, asyncio.Future] = {}

        def begin(i: int):
            if i < len(chunks) and i not in pending:
                pending[i] = asyncio.ensure_future(self.tts.start_clip(chunks[i], language, engine))

        try:
            begin(0)
            for i, chunk in enumerate(chunks):
                if self._interrupted:
                    break
                try:
                    clip = await pending.pop(i)
                except Exception as exc:  # noqa: BLE001
                    nxt = [e for e in engines if e != engine]
                    log.warning("TTS %s failed on chunk %d (%s)", engine, i + 1, exc)
                    if not nxt:
                        if i == 0:
                            raise
                        break
                    engine = nxt[0]  # the rest of this reply moves to the next engine
                    for fut in pending.values():
                        fut.cancel()
                    pending.clear()
                    log.info("rest of the reply continues on %s", engine)
                    try:
                        clip = await self.tts.start_clip(chunk, language, engine)
                    except Exception:  # noqa: BLE001
                        log.exception("fallback TTS failed too")
                        break
                begin(i + 1)  # make the next chunk while this one plays
                if i == 0:
                    log.info("TTS first audio ready (%.1fs, %s, %d chunk(s))", time.monotonic() - t0, engine, len(chunks))
                    if self.hud is not None:
                        self.hud.debug("tts", f"{engine} · first audio {time.monotonic() - t0:.1f}s · {len(chunks)} chunk(s)",
                                       engine=engine, seconds=round(time.monotonic() - t0, 2), chunks=chunks,
                                       streamed=not isinstance(clip, (bytes, bytearray)))
                await self._play_audio(clip, len(chunk))
        finally:
            for fut in pending.values():
                fut.cancel()

    async def _play_audio(self, audio, text_len: int) -> None:
        """Play bytes (a finished clip) or an ``AudioStream`` (audio still arriving)."""
        streaming = not isinstance(audio, (bytes, bytearray))
        path = None
        try:
            is_wav = True if streaming else audio[:4] == b"RIFF"
            options = "-loglevel error"
            if is_wav and (af := wav_filters(self.cfg)):  # Phonon: speed/volume are applied here
                options += f" -af {af}"
            if streaming:
                source = discord.FFmpegPCMAudio(audio, pipe=True, options=options)
            else:
                fd, path = tempfile.mkstemp(suffix=sniff_ext(audio), prefix="theo_")
                os.close(fd)
                with open(path, "wb") as f:
                    f.write(audio)
                source = discord.FFmpegPCMAudio(path, options=options)
            if self.voice.is_playing():
                self.voice.stop_playing()
            if self.sink:
                self.sink.reset_barge_in()
            done = asyncio.Event()

            def _after(error):
                if error:
                    log.warning("playback finished with error: %s", error)
                if self._loop:
                    self._loop.call_soon_threadsafe(done.set)

            self._speaking = True
            try:
                self.voice.play(source, after=_after)
                timeout = min(300.0, 8.0 + text_len * 0.08)
                try:
                    await asyncio.wait_for(done.wait(), timeout=timeout + 30)
                except asyncio.TimeoutError:
                    log.warning("playback exceeded %.0fs; forcing stop", timeout)
                    self.voice.stop_playing()
            finally:
                self._speaking = False
        finally:
            if streaming:
                audio.close()
            if path:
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
