# Theo — Research notes & validation evidence

Date: 2026-12-19. Decisions below were verified by reading upstream docs and by
**live tests** from the dev sandbox (§5) — not just by folklore.

## 1. Discord SDK for voice *receive*

The deciding requirement: the bot must **receive** channel audio (most bots only
send). Options considered:

| Library | Voice receive | Verdict |
| --- | --- | --- |
| **discord.py 2.x** (Rapptz) | Core deliberately does **not** include it — maintainer's position in RFC issue #1094 ("voice receive does not belong in the library"); the endorsed path is an extension | chosen, via the extension below |
| **Pycord** | built-in `VoiceClient` receive support | fork's maintenance cadence and API drift vs discord.py made it runner-up |
| **nextcord / disnake** | built-in receive | same story; PEP-level differences not worth it for one feature |
| Roll-your-own UDP reader | — | re-implementing the voice protocol (encryption, opus, speaking frames) is a whole project |

**Chosen: `discord.py` + `discord-ext-voice-recv`** (by imayhaveborkedit, on
PyPI: `discord-ext-voice-recv`). The API mirrors discord.py's send path:
`await channel.connect(cls=voice_recv.VoiceRecvClient)`, then
`client.listen(sink)` where a custom `AudioSink` gets
`write(user, VoiceData)` with `VoiceData.pcm` (48 kHz stereo s16) and per-user
attribution — exactly the hook Theo's VAD needs. Installed and inspected:
`VoiceRecvClient.listen/stop_listening/stop_playing/is_playing` all present
(discord.py 2.7.1 confirmed alongside).

Caveats accepted:
- Experimental (upstream's words); breaking changes possible → version pin and a
  watchdog are roadmap items.
- Known issue #27 "bot suddenly stops listening" on long sessions — mitigation
  documented in ARCHITECTURE §8.
- `SilenceGeneratorSink` is broken (we don't use it; we're fine with Discord's
  own idle behavior).

## 2. STT on CPU — moonshine-voice

The owner's pick (and the community's): open STT roundups rank moonshine as
the best CPU option for realtime voice agents, and it replaces the original
whisper plan.

| Engine | CPU story | Notes |
| --- | --- | --- |
| **moonshine-voice** (Moonshine AI) | native C engine (`libmoonshine.so`) shipped inside the wheel + quantized `.ort` weights — **no torch/transformers dependency at all** | **chosen**: `tiny-streaming` by default, `small`/`medium-streaming` documented upgrades |
| faster-whisper (CTranslate2) | int8 on CPU | original v0 plan; reads every sentence as 30 s of audio, which is slow for short turns on CPU — replaced |
| whisper.cpp | GGML C++ | strong alternative, but adds a native binary build; moonshine ships its engine in the wheel |
| Vosk / pocketsphinx | light | accuracy not competitive with modern streaming models |
| cloud STT | — | violates CPU-only/offline-friendly goal and adds cost |

**Measured live in the sandbox** (moonshine-voice 0.1.6, edge-tts→16 kHz mono
clips, exact transcript check):

| Model | 4.06 s clip | 3.14 s clip | Transcript |
| --- | --- | --- | --- |
| tiny-streaming | **0.35 s** | 0.21 s | perfect |
| small-streaming | 1.56 s | 1.30 s | perfect |
| medium-streaming | 2.07 s | 1.95 s | 1 dropped period |

Model download (tiny-streaming, ~45 MB from `download.moonshine.ai`, cached in
`~/.cache/moonshine_voice`): 1.8 s on the sandbox link.

**Keyterm biasing matters for the wake word**: the control clip
("Theo, can you tell me what time it is right now please?") came back as
*"Do you tell me…"* without keyterms and as a perfect *"Theo, …"* with
`set_keyterms(["Theo"])` — so the wake words are injected at model load
(`theo/voice/stt.py`).

Trade-offs accepted:
- One model per language, fixed up front (`STT_LANGUAGE`) — no auto-detect.
  Published languages: en, es, de, ja, ko, vi, uk, zh, tl, ar. Sinhala/Tamil
  are not published; the LLM persona and TTS stay multilingual regardless,
  and text-channel chat works in any language.
- English models are MIT-licensed; the loader prints a non-commercial
  Moonshine Community License warning for non-English models — fine for this
  private dev bot, verify model cards before any commercial use.

## 3. VAD

| Option | Verdict |
| --- | --- |
| **webrtcvad** | chosen — frame-level (10/20/30 ms @ 8/16/32/48 kHz), microseconds per frame, pure C wheel (`webrtcvad-wheels`), zero ML runtime |
| Silero VAD | better in noise, needs torch/onnxruntime — roadmap upgrade candidate, pluggable behind `SpeechTracker` |
| whisper-family clip-level VAD filters | operate on whole clips (post-buffer), not on live frames — not applicable to our frame-level design |

Aggressiveness set to 2 (balanced); exposed for tuning via code constant.

## 4. TTS

| Option | Verdict |
| --- | --- |
| **edge-tts** | chosen per requirements — free, high-quality Microsoft neural voices, streaming chunks, async-native |
| Piper | excellent offline option, roadmap as fallback (edge-tts has no SLA) |
| gTTS | robotic, no streaming |
| cloud TTS (Azure/AWS/ElevenLabs) | costs money, against the free/CPU brief |

Voice IDs were **verified live against the current edge-tts 7.4.2 catalog** —
note `de-DE-KatjaNeural`/`fr-FR-DeniseNeural` are retired (now
`de-DE-TanjaNeural`/`fr-FR-YvetteNeural`); Sinhala `si-LK-ThiliniNeural` and Sri
Lankan Tamil `ta-LK-SaranyaNeural` exist and are wired into
`theo/voice/tts.py`. Default `en-US-EmmaMultilingualNeural` covers every other
language.

## 5. LLM endpoint — live validation

Model: `thinkingmachines/inkling-2-mini` @ `https://integrate.api.nvidia.com/v1/chat/completions`.
Executed from the sandbox on 2026-12-19 with the user's key (passed as env var
only; never stored/committed):

1. **Streaming**: HTTP 200, clean SSE; `choices[0].delta.content` carries the
   answer; the model also streams `reasoning_content` deltas even with
   `reasoning_effort=none` — Theo captures both, speaks only `content`, logs
   reasoning at DEBUG.
2. **Multilingual**: replied in Chinese to Chinese input (`我现在没法实时看到钟表…`)
   with a mirror-the-language system prompt — persona requirement confirmed.
3. **Tool calling (native OpenAI format)**: with a `tools` schema
   (`list_voice_members`), the model emitted
   `tool_calls[{index:0, id:'call-a90181ca-…', function:{name:'list_voice_members', arguments:'{}'}}]`
   — streaming chunks concatenate per `index`; ids must be echoed back in the
   `tool` message (`tool_call_id`). This is exactly what `theo/llm/client.py`
   implements; the sample conversation is the acceptance evidence.

## 6. End-to-end pipeline test (CPU round trip)

- edge-tts synthesis (en + zh): ~0.3 s per phrase, mp3 out ✓
- ffmpeg resample to 16 kHz mono ✓ (toolchain: Python 3.12.16, ffmpeg on PATH)
- moonshine STT: **fully validated in the sandbox** — wheel install (no torch),
  CDN download, transcription timing/accuracy and keyterm biasing per §2;
  wired through `theo/voice/stt.py` and smoke-tested via the wrapper.
- NVIDIA NIM: see §5.

## 7. Security posture (dev-only, per the owner's brief)

No safety filtering layer in v1 (dev bot). Hard hygiene kept regardless:
secrets only in `.env` (git-ignored), no keys in logs, tool results are
stringified, tools can't raise into the bot loop. Revisit before any public
deployment.

## 8. Sources

- discord.py voice-receive RFC: <https://github.com/Rapptz/discord.py/issues/1094>
- discord-ext-voice-recv: <https://github.com/imayhaveborkedit/discord-ext-voice-recv>
  (PyPI: `discord-ext-voice-recv`; listening issue #27)
- moonshine (toolkit + docs): <https://github.com/moonshine-ai/moonshine>
  (PyPI: `moonshine-voice`; docs: <https://moonshine-voice.readthedocs.io>)
- community CPU-STT consensus check: <https://micdrop.dev/blog/top-open-source-speech-to-text-models>
- edge-tts: <https://github.com/rany2/edge-tts> (voice list verified via `list_voices()`)
- NVIDIA NIM API reference (streaming + tool calling):
  <https://docs.nvidia.com/nim/large-language-models/reference/api-reference>
- openWakeWord (roadmap): <https://github.com/dscripka/openWakeWord>
- webrtcvad wheels: <https://pypi.org/project/webrtcvad-wheels/>
