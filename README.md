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
    commands.py        /tts /stt /wake /llm /settings /access
    access.py          Discord role -> access level, @require(Level.X) for commands
    settings.py        settings.json overrides saved by the commands
    llm/
      client.py        NIM streaming client + tool-call parsing (validated live)
      tools.py         permissioned tool registry (voice, leave, reset, time, dice...)
      loop.py          the LLM <-> tools loop shared by voice and text
      history.py       rolling OpenAI-format conversation memory (+ rollback)
    voice/
      session.py       per-guild orchestrator: STT -> wake -> LLM(+tools) -> TTS
      receiver.py      discord-ext-voice-recv sink (per-user VAD + barge-in)
      vad.py           PCM conversion + webrtcvad utterance state machine
      stt.py           moonshine-voice wrapper (CPU, keyterm-biased)
      tts.py           edge-tts wrapper with per-language voices
      wakeword.py      fuzzy wake word + per-user unlock windows
      awareness.py     who is talking to whom + rolling room log
      voices.py        live Edge voice catalog by gender / language / country
  docs/
    ARCHITECTURE.md    pipeline, threading model, state machines, tuning
    RESEARCH.md       SDK/engine comparisons + live validation evidence
    ROADMAP.md         milestone plan M1-M7
  tests/               pytest suite (python -m pytest)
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
- The first global slash-command sync can take a while to appear in the
  Discord client; Theo now syncs per server, so this is instant.

## License

MIT — see [LICENSE](LICENSE).

## Changing settings live (slash commands)

Changes apply immediately and are saved to `settings.json`, which overrides
`.env` until `/settings reset`. Who may run what is decided by Theo's own
[access levels](#who-can-do-what-roles-and-access-levels), not by Discord's
per-command permissions, so a "DJ" role can change the voice without being an
admin.

| Command | Level | What it does |
| --- | --- | --- |
| `/tts browse [gender] [language] [country]` | trusted | Browse voices by category; pick from a menu, **Preview**, then **Use this voice**. Language and country suggestions cascade (pick *Sri Lanka* and only its languages are offered) |
| `/tts voice` | trusted | Pick a voice by name. Autocomplete respects the optional gender / language / country filters; the voice is test-synthesized before it is saved |
| `/tts voices [gender] [language] [country] [locale] [search]` | member | List voices |
| `/tts speed` `/tts pitch` `/tts volume` `/tts test` `/tts reset` | trusted | Fine-tune and audition |
| `/join` `/status` | member | |
| `/leave` `/say` `/reset` | trusted | |
| `/stt model` | admin | Switch Moonshine tiny / small / medium |
| `/wake mode` | admin | `auto` (no wake word 1:1), `always`, `off` |
| `/llm [model] [temperature]` | admin | Change the NIM model (verified with a test call first) |
| `/settings [reset]` | admin | Show everything / clear saved overrides (access roles are kept) |
| `/access role` `clear` `default` `list` `whoami` | admin / member | Map Discord roles to levels |

The voice list is fetched from Microsoft at startup and cached in
`voices_cache.json`, so nothing about voices is hard-coded. Language and country
are read from each voice's Edge description (e.g. *Sinhala (Sri Lanka)*).

Slash commands are synced to each server Theo is in at startup (and when he
joins one), so they appear immediately. The startup log prints what was synced.

## What Theo can do by voice

Beyond the basics, these tools are available to the language model (each has a
minimum access level, enforced in code, not just in the prompt):

| Tool | Level | Example |
| --- | --- | --- |
| time, dice, who is in the channel, channel info, `who_am_i`, `list_voices` | guest | "Theo, who am I to you?" |
| `change_voice` | trusted | "Theo, switch to a male Australian voice" / "the next one" |
| `set_voice_style` | trusted | "Talk a bit slower and deeper" |
| `leave_voice_channel` | trusted | "Theo, you can go now" (says goodbye, then leaves) |
| `reset_conversation` | trusted | "Forget everything we said" |
| `set_wake_mode` | admin | "Only answer when I say your name" |

Add your own in `theo/llm/tools.py` with `@registry.register(schema, min_level=Level.X)`.

## Language model providers (and the self-hosted backup)

Theo tries the providers in `LLM_PROVIDERS` in order (default `nim,ollama`). If
NVIDIA is slow, rate-limited or gone, the next one answers, and a provider that
failed is skipped for `LLM_COOLDOWN_S` seconds so it does not slow every turn.
`/status` shows which one answered last; `/llm primary:ollama` swaps the order live.

```
ollama pull qwen2.5:3b        # on the machine that runs Ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5:3b
```

On a CPU use a small model: `qwen2.5:3b` (good default, supports tools),
`llama3.2:3b`, or `qwen2.5:1.5b` when speed matters more than quality. Models
without tool support still work, just without tools. To go fully self-hosted set
`LLM_PROVIDERS=ollama`.

## Speech engines

`TTS_PROVIDERS=phonon,edge`: [Phonon](https://github.com/gradium-ai/xn-ptts)
(self-hosted, OpenAI-compatible) speaks first, Edge is the fallback and handles
every language Phonon does not (`PHONON_LANGUAGES`). Set `PHONON_BASE_URL`
to enable it; Theo checks the server and lists its voices at startup. Replies are
cut into sentences, and playback starts as soon as the first one is ready.
A voice picked with `/tts voice` (an Edge voice) always uses Edge; `phonon:Zoey`
forces Phonon. `/tts engine` changes the order live.

## Memory and personality

Theo remembers people between conversations: who they are, what they like, how
they want to be addressed, who their friends are and what they said they would
do ("how did the exam go?"). It is a small SQLite database (`theo_memory.db`),
with privacy rules (private things are only used one-on-one, secrets are never
stored) and per-person control: `/memory view | forget | export | wipe`. How it
works and why: [docs/MEMORY.md](docs/MEMORY.md). Personality lives in
`theo/llm/prompts.py`; add your own touches with `THEO_PERSONA_EXTRA`
(for example *"You are a woman called Theo who loves astronomy."*).

## Who is Theo talking to?

With one human in the channel Theo just answers. With several people he works
out whether a remark is for him (`theo/voice/awareness.py`):

1. Said his name: answer.
2. Opened with someone else's name ("Sam, did you see...") and no wake word: ignore.
3. The same person replies within `FOLLOW_UP_S` after Theo answered them and nobody else spoke: follow-up, answer.
4. Still inside the 3-minute window but not an obvious follow-up: the model decides,
   and replies `<silent>` (never spoken, and erased from memory) if it was not meant for him.
5. Anything else: ignore.

Theo also keeps a short rolling log of what everyone said, so he knows the
room context when someone does ask him something, and he is told each
person's name and access level. **Privacy:** the log lives only in memory, is
dropped after `ROOM_CONTEXT_S` seconds, and is only shown to the model when
someone addresses Theo. Set `ROOM_CONTEXT_S=0` to disable it entirely.

## Who can do what: roles and access levels

| Level | Meaning |
| --- | --- |
| `blocked` | Theo ignores them completely (not even transcribed) |
| `guest` | Can talk to Theo and use harmless tools |
| `member` | The default for everyone |
| `trusted` | Can change Theo's voice, make him leave, reset memory, `/say` |
| `admin` | Models, wake mode, role mapping. Discord *Administrator* / *Manage Server* count as admin |
| `owner` | The server owner and anyone in `THEO_OWNER_IDS` |

**Automatic setup:** on startup (and when joining a server) Theo creates the roles
**Theo Trusted**, **Theo Admin**, **Theo Guest** and **Theo Blocked** if they are
missing (needs *Manage Roles*; `AUTO_SETUP=false` disables it) and maps them to
their levels. Then you only assign those roles to people. `/access setup` re-runs
it. To use your own roles instead, map them by hand:

```
/access role  role:@DJ     level:trusted
/access role  role:@Muted  level:blocked
/access default level:guest      # everyone without a mapped role can only chat
/access list
```

A person's level is the **highest** of their mapped roles, their Discord
permissions and the server default (`blocked` wins over everything except
owner). To restrict newcomers, lower the default and promote roles instead of
mapping a role to `guest`. You can only hand out levels below your own. Mappings
are per server and kept in `settings.json`.

## Discord actions (Theo "uses Discord like a person")

Theo can list/read channels, send messages and DMs, move/mute/timeout/kick members, create/delete channels and change roles, but only when the person asking has the required access level. Safety rules: hierarchy is checked (nobody can act on someone above them), mentions are never pinged, actions are rate-limited (6/min per server) and audited, and risky ones (DM, timeout, kick, delete channel, change role) are two-step: Theo asks, and the same person must confirm in a later turn within 90 seconds. Give the bot the matching Discord permissions (Manage Roles, Manage Channels, Kick/Moderate Members, Move/Mute Members) for the actions you want.

## HUD: Theo's desk

Discord bots cannot officially stream video or "Go Live" (the libraries that do use user tokens, against Discord's ToS), so Theo serves a web page instead, and you share that tab into the call or capture it in OBS. Discord keeps doing voice activity detection; the HUD is the interface.

The page is a **desk**: a free-form workspace of windows Theo (and you) can use. She can put notes, lists, code, metrics, charts, search results, web pages in a reading view, live site frames, and small **playground** apps (sandboxed HTML/JS) on it. Windows can be dragged, resized, maximised, pinned and closed; the desk is saved and survives restarts. There is a **Call** tab (transcript, roster, orb) and a **Mind** tab (her mood, needs, goals, interests, and what she has been up to). At the bottom you can type to her (it is treated as speaking to her, no wake word) or `/open <url>` to read a page on the desk.

1. Set `HUD_ENABLED=true` (and optionally `HUD_PORT`, `HUD_PUBLIC_URL`) and restart.
2. Run `/hud link` in Discord. You get a **one-time passport link** (valid 2 minutes, single use, bound to your Discord account and your access level). Opening it signs that browser in with a secure cookie; anyone else holding a used or expired link gets nothing. `/hud revoke [member]` ends sessions, `/hud who` lists them (admin). Put the HUD behind HTTPS if it is exposed beyond your LAN. `HUD_VIEWER_TOKEN` optionally enables a view-only legacy bearer token.
3. The HUD is the main interface: Desk (windows and block boards Theo composes with `hud_template`, `hud_compose`, `hud_patch`, `hud_layout`, `hud_theme`, `hud_scene`), Call, Mind, and an admin-only Debug console (LLM prompts/replies, tools, STT, TTS, logs, life loop). Press Ctrl/Cmd+K for commands.
4. Voice replies are rewritten into spoken English, and each reply uses one TTS engine (Phonon streams when the server supports it).
5. Set `THEO_OWNER_IDS` to your Discord id so typed lines are attributed to you (otherwise she only accepts them when exactly one human is in the call).

## The internet (free, no keys)

Theo can search and read the web with `web_search` and `open_page`: search goes through the `ddgs` package, then DuckDuckGo's HTML page, then Wikipedia as a last resort. Pages are fetched with a public-IP-only guard (no localhost/LAN, http/https only, redirects re-checked), turned into a clean reading view, and always handed to the model as untrusted data. Tune with `WEB_*` in `.env`, or `WEB_ENABLED=false` to switch it off. Check search from the host with `python -c "from ddgs import DDGS; print(DDGS().text('test', max_results=2))"`.

## Free time (the "AI life" experiment)

When nobody has talked to her for a while (`LIFE_IDLE_S`), every `LIFE_TICK_S` she may spend a short episode on something she feels like: **explore** (search and read), **build** (make something on the desk), **reflect** (journal, goals), **reach out** (say one thing to whoever is in the call) or **rest**. What she picks depends on three simple drives (energy, curiosity, social), so there is a reason behind each choice. Each episode uses a restricted toolset (web, desk, her journal; no Discord actions or DMs), is capped (`LIFE_MAX_STEPS`, `LIFE_EPISODES_PER_HOUR`), stops the instant someone talks to her, and ends with a first-person journal entry. Interests, goals and "things I want to tell you" carry into later conversations.

Everything is in `theo_life.db` (SQLite: journal, interests, goals, episodes with chosen urge, tools used and mood). `/life export` gives it as JSON for analysis. Commands: `/life status|journal` (members), `/life pause|resume|speak|now|export` (admins). It is on by default; pause it with `/life pause` or `LIFE_ENABLED=false`.

`/hud start|stop|clear` control the optional live embed in a text channel. Private memory tools are never shown on the HUD. A native Discord Activity (Embedded App SDK) is a possible future step.
