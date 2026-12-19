# Theo — Architecture

Version 0.1 (foundation). Companion: [RESEARCH.md](RESEARCH.md) for why each
component was chosen, with live validation evidence.

## 1. Bird's-eye view

```
 Discord voice channel
        │  opus over UDP (Discord gateway protocol)
        ▼
 voice_recv.VoiceRecvClient          (discord-ext-voice-recv; reader thread)
        │  decoded PCM 48 kHz stereo s16le, per-user (SSRC resolved to Member)
        ▼
 TheoSink.write()                    theo/voice/receiver.py  [reader thread]
        │  48k stereo → 16k mono (vad.py) → 30 ms frames → webrtcvad
        │  per-user SpeechTracker state machine:
        │     pre-roll ring buffer → speech → trailing silence ⇒ UTTERANCE
        │  barge-in: 300 ms sustained speech while playing ⇒ stop playback
        ▼
 asyncio.run_coroutine_threadsafe(...)         [crossing into the event loop]
        ▼
 VoiceSession._worker()              theo/voice/session.py  [asyncio]
        │  queue consumed one utterance at a time
        ▼
 MoonshineSTT.transcribe()            theo/voice/stt.py   [thread via to_thread]
        │  float32 16 kHz → moonshine tiny-streaming (CPU, quantized .ort)
        ▼
 wake-word gate                      theo/voice/wakeword.py
        │  locked? fuzzy "theo" match ⇒ unlock 180 s window for that user
        ▼
 NIMClient.chat()                    theo/llm/client.py  [to_thread]
        │  SSE stream → content / reasoning_content / tool_calls
        │  tool loop: registry.execute(...) → append tool msgs → re-ask
        ▼
 EdgeTTS.synthesize()                theo/voice/tts.py   [async]
        │  per-language neural voice → mp3 bytes
        ▼
 FFmpegPCMAudio → voice.play()       (playback thread, 48 kHz stereo)
```

Text channel mention/DM path: `bot.on_message → _run_text_turn` — same LLM +
tools loop, no TTS.

## 2. Threading & async model

| Thread | Owner | Does |
| --- | --- | --- |
| asyncio event loop | discord.py | gateway, session worker, TTS, tool exec, playback control |
| voice reader thread | discord-ext-voice-recv | UDP → opus decode → `TheoSink.write` |
| ffmpeg playback thread | discord.py | reads mp3 via pipe, feeds opus encoder |
| `to_thread` pool | our code | blocking NIM `requests` and moonshine inference |

Crossings: sink → loop via `run_coroutine_threadsafe` (utterances, barge-in);
playback `after` callback → loop via `call_soon_threadsafe(done.set)`.
Blocking calls (moonshine, HTTP) never run on the loop — the gateway stays healthy.

## 3. Turn-taking state machine (per user, in `SpeechTracker`)

```
 idle ──speech──▶ speaking ──silence ≥ VAD_SILENCE_MS──▶ emit utterance ──▶ idle
   │                 │
   │ ring buffer     │ hard cap VAD_MAX_UTTERANCE_S forces emit (long monologue)
   │ (pre-roll)      │ speech_ms < VAD_MIN_SPEECH_MS on emit ⇒ discard blip
```

Session-level states: `LISTENING → THINKING → SPEAKING → LISTENING`.
Utterances are serialized through a queue, so only one turn runs at a time.

**Barge-in** is deliberately decoupled from the state machine: the sink fires it
on sustained speech *while `voice.is_playing()`*, immediately stops playback;
the interrupting utterance is processed normally once it completes.

## 4. Audio formats

| Stage | Format |
| --- | --- |
| Discord receive | opus 48 kHz stereo → decoded PCM s16le |
| VAD + moonshine | 16 kHz mono s16 → float32 (engine native) |
| LLM | plain text; system prompt carries speaker/roster/time context |
| edge-tts out | mp3 (24 kHz-ish, voice-dependent) |
| playback | FFmpegPCMAudio → 48 kHz stereo s16le → opus to Discord |

Resampling is plain 3:1 average + channel mean — cheap and adequate for VAD;
moonshine itself is robust to it. If quality matters later, swap in `soxr`
(roadmap).

## 5. Conversation memory

`ConversationHistory` (OpenAI message format, default 40 messages, per guild).
The system message is *replaced each turn* with fresh context: speaker,
voice-channel roster, time, persona rules (multilingual mirroring, spoken
brevity). Tool turns append `assistant.tool_calls` + `tool` messages, so the
model sees its own tool history. Trimmed history never leaves dangling `tool`
messages (API requirement).

Speaker names are embedded as `[Display Name]: text` user messages — the model
knows who said what without separate per-user histories.

## 6. Wake word + unlock windows

v1 is **transcript-based**: every utterance is transcribed; when locked, a
fuzzy match (exact, or Levenshtein ≤ 1 for latin words; substring for CJK)
unlocks a 180 s always-on window for *that user*. Rationale: zero extra models,
latency, or CPU; the STT pass is already paid for. Trade-off: the wake check
happens after transcription, so wake-word latency = STT latency (measured
0.21 s for a 3 s utterance on tiny-streaming — RESEARCH.md §2).

The wake words are also injected into the recognizer as **keyterms** at model
load (`set_keyterms`): without that bias, clean "Theo, can you…" audio came
back as "Do you…" in a control test; with it, the wake word transcribes
reliably (RESEARCH.md §2).

Upgrade path (roadmap): `openWakeWord` ONNX on the 30 ms frames directly —
wakes before STT, works on non-transcribable mumbles. The interface
(`WakeWordDetector`) was kept deliberately simple for that swap.

## 7. Tool calling

`ToolRegistry` maps OpenAI JSON schemas to async functions taking a
`ToolContext` (guild, voice channel, members, speaker, bot user). Built in:
`list_voice_members`, `get_voice_channel_info`, `get_current_time`,
`roll_dice`. Tools are executed inside the turn loop; results return to the
model as `tool` messages. Tools never raise into the loop — errors become
string results the model can react to.

Validated against the live endpoint (see RESEARCH.md §5): the model streams
proper `tool_calls` chunks with call ids that must be echoed back.

## 8. Failure modes & mitigations

| Risk | Mitigation in code | Bigger fix (roadmap) |
| --- | --- | --- |
| voice-recv listening dies after hours (ext issue #27) | `reconnect=True` on connect; teardown on bot voice-state change | session watchdog + auto-relisten |
| mic echo of Theo's own voice triggers barge-in | 300 ms sustained-speech rule, VAD aggressiveness 2, `ECHO_GUARD_MS` post-speech blip drop | AEC (WebRTC audio processing) |
| NIM 429/5xx | 2 retries with backoff in `NIMClient` | jitter + circuit breaker |
| moonshine first-load/download (CDN, cached) | warmup task at startup | — |
| Empty channel | auto-teardown when no humans remain | — |
| Long monologues | 15 s hard utterance cap, then re-segmentation | streaming STT |

## 9. CPU budget (4 threads measured on the reference host)

- moonshine tiny-streaming: measured ~0.09× real-time (0.35 s for a 4 s
  utterance) — no longer the dominant per-turn cost.
- webrtcvad: microseconds per 30 ms frame.
- ffmpeg transcode: one process, negligible.
- The LLM and TTS are network-bound, not CPU.

## 10. Config reference

See `.env.example` — every knob is annotated there; `theo/config.py` is the
source of truth.

## 11. Not in v1 (tracked in issues)

Streaming chunked TTS (speak while generating), openWakeWord, AEC, Piper
offline TTS fallback, per-guild personas, Docker packaging, a small test suite,
prompt caching for long histories, /conversation subcommands for locking and
naming speakers, multi-guild tuning.
