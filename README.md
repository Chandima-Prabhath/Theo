# Theo

A **CPU-only, voice-call AI assistant** for Discord. Theo joins your voice channel,
listens, understands, and talks back — with real tool calls.

- **LLM**: NVIDIA-hosted `thinkingmachines/inkling-2-mini` via the OpenAI-compatible
  NIM endpoint (`integrate.api.nvidia.com/v1`) — streaming, with **native tool calls**
- **STT**: `moonshine-voice` `tiny-streaming` on CPU — realtime (measured: 0.35 s
  for 4 s of speech), native C engine (no torch at all), wake words injected as
  keyterms; English + 9 more languages (Sinhala/Tamil not published yet)
- **VAD / turn taking**: `webrtcvad` with a per-user utterance state machine
- **TTS**: `edge-tts` — free Microsoft neural voices, per-language (Sinhala and
  Sri Lankan Tamil included)
- **SDK**: `discord.py` 2.x + the `discord-ext-voice-recv` extension for receiving audio

No GPU anywhere: moonshine, VAD and playback run on a few CPU threads; the LLM
and TTS are remote APIs. No ML framework is installed either — the moonshine
engine ships as a native library inside its wheel. Expect it to run comfortably
on ~1-2 GB RAM and 2+ CPU cores.

> **Status**: foundation scaffold. The voice pipeline is wired end to end; the
> LLM endpoint (streaming + tool calls + multilingual), edge-tts, and moonshine
> STT (install, model download, transcription timing/accuracy, keyterm biasing)
> were integration-tested live from the dev sandbox, and all modules import-check
> cleanly. The Discord glue needs a bot token and a first run against a real
> voice channel. See [docs/ROADMAP.md](docs/ROADMAP.md) for the milestone order,
> tracked as GitHub issues #1-#8 on this repo (one per milestone, plus
> multilingual STT and a voice-recv watchdog).

## How it listens ("wake word + window")

1. Theo hears every utterance in the channel (VAD-segmented, per speaker).
2. Say **"Theo"** (fuzzy: *tayo, teo, tio*) — that user unlocks a 180 s
   always-on window: just talk, no wake word needed. Any activity refreshes it.
3. While unlocked, replies stream: moonshine transcribes → the LLM answers (with
   tools) → edge-tts speaks the reply.
4. **Barge-in**: start talking while Theo is speaking and it stops to listen.

## Quickstart

**Prereqs**: Python 3.10+ (3.12 tested — stick to 3.12 if you can), `ffmpeg` on PATH, git.

```bash
git clone https://github.com/Chandima-Prabhath/Theo.git
cd Theo
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: DISCORD_TOKEN + NVIDIA_API_KEY (see below)
python -m theo
```

First run downloads the moonshine model (~45 MB for `tiny-streaming`) from the
moonshine CDN and caches it in `~/.cache/moonshine_voice`. No torch involved.

**Discord bot setup** (one-time):

1. Create an application at <https://discord.com/developers/applications> → add a Bot.
2. Enable **privileged intents**: *Server Members Intent* and *Message Content Intent*.
3. Copy the bot token into `DISCORD_TOKEN`.
4. Get your `NVIDIA_API_KEY` from <https://build.nvidia.com>.
5. Invite the bot with scopes `bot applications.commands` and permissions:
   View Channels, Connect, Speak, Use Voice Activity, Send Messages, Read Message History:

```
https://discord.com/api/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=2097232641280
```

**Use it**: join a voice channel → `/join` → say "Theo, who's here?" → talk.
Slash commands: `/join` `/leave` `/status` `/say <text>` `/reset`.
Mention `@Theo` in any text channel (or DM) for the same brain in text.

## Layout

```
.                       run `python -m theo` from here
  requirements.txt      dependencies
  .env.example          annotated configuration template (copy to .env)
  theo/
    main.py            entry point (python -m theo)
    config.py          env-driven configuration
    bot.py             slash commands, text fallback, session management
    llm/
      client.py        NIM streaming client + tool-call parsing (validated live)
      tools.py         tool registry: list_voice_members, channel info, time, dice
      history.py       rolling OpenAI-format conversation memory
    voice/
      session.py       per-guild orchestrator: STT -> wake -> LLM(+tools) -> TTS
      receiver.py      discord-ext-voice-recv sink (per-user VAD + barge-in)
      vad.py           PCM conversion + webrtcvad utterance state machine
      stt.py           moonshine-voice wrapper (CPU, keyterm-biased)
      tts.py           edge-tts wrapper with per-language voices
      wakeword.py      fuzzy wake word + per-user unlock windows
  docs/
    ARCHITECTURE.md    pipeline, threading model, state machines, tuning
    RESEARCH.md       SDK/engine comparisons + live validation evidence
    ROADMAP.md         milestone plan M1-M6
  scripts/
    verify_theo_moonshine.py  end-to-end integration check (run after install)
    moonshine_smoke.py        STT accuracy/latency probe on synthetic speech
    test_nim.py               live NIM endpoint probe (streaming + tool calls)
    make_github_issues.sh     bootstrap the roadmap issues on a fresh fork (needs gh)
```

## Tuning

All knobs live in `.env` — see `.env.example` for the annotated list. Highlights:

| Problem | Knob |
| --- | --- |
| Theo answers too slowly after you stop | `VAD_SILENCE_MS` (try 500-800) |
| Theo misses short words / cuts you off | `VAD_MIN_SPEECH_MS` / `VAD_PRE_ROLL_MS` |
| Wrong-wake triggers | `WAKE_WORD_VARIANTS` (remove loose variants) |
| Want STT in another language | `STT_LANGUAGE` (en, es, de, ja, ko, vi, uk, zh, tl, ar) |
| STT accuracy on strong CPUs | `STT_MODEL=small-streaming` or `medium-streaming` |
| Echo makes Theo interrupt itself | raise `BARGE_IN_MIN_SPEECH_MS`, `ECHO_GUARD_MS` |

## Known caveats

- `webrtcvad-wheels` ships prebuilt wheels only for already-released CPython versions. On a brand-new Python (e.g. 3.15) pip falls back to compiling it from source, which needs the Python dev headers — `sudo apt install python3-dev` (Debian/Ubuntu) or `sudo dnf install python3-devel` (Fedora); the build then fails with `Python.h: No such file or directory` when they are missing. A 3.12 venv (`uv venv --python 3.12`) skips the compiler entirely.
- `discord-ext-voice-recv` is **experimental** (upstream is aware; it's the
  recommended path for voice-receive in the discord.py ecosystem). A
  watchdog/heartbeat for long sessions is on the roadmap.
- No acoustic echo cancellation: if a user's mic picks up Theo's voice, the
  300 ms sustained-speech rule + echo guard mitigate it but can't fully
  eliminate it (see `docs/ARCHITECTURE.md`).
- STT is English by default (`STT_LANGUAGE` switches to nine more languages,
  one model each). Sinhala/Tamil speech is not transcribable with published
  moonshine models yet — text-channel chat in any language still works, and
  TTS can still speak Sinhala/Tamil.
- edge-tts is a free community service with no SLA — for production, look at
  self-hosted Piper (roadmap).
- The first global slash-command sync can take a few minutes to appear in the
  Discord client.

## License

MIT — see [LICENSE](LICENSE).

## Changing settings live (slash commands)

Available to members with *Manage Server* (adjust under Server Settings →
Integrations). Changes apply immediately and are saved to `settings.json`, which
overrides `.env` until `/settings reset`.

| Command | What it does |
| --- | --- |
| `/tts voice` | Pick a voice. Autocomplete searches the live Edge voice list; the voice is test-synthesized (preview attached) before it is saved |
| `/tts voices [locale] [gender] [search]` | Browse voices, e.g. `locale: si-LK` |
| `/tts speed` `/tts pitch` `/tts volume` | Fine-tune delivery |
| `/tts test [text] [voice]` | Hear a sample (sent as an mp3) without saving |
| `/tts reset` | Back to defaults |
| `/stt model` | Switch Moonshine tiny / small / medium (bigger = more accurate, slower) |
| `/wake mode` | `auto` (no wake word 1:1), `always`, `off` |
| `/llm [model] [temperature]` | Change the NIM model (verified with a test call first) |
| `/settings [reset]` | Show everything / clear saved overrides |

The voice list is fetched from Microsoft at startup and cached in
`voices_cache.json`, so nothing about voices is hard-coded.
