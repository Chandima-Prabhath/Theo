# Theo Roadmap

Milestone-ordered plan. Tracked as GitHub issues on this repo (#1-#8, created
2026-12-19: one per milestone, plus multilingual STT and a voice-recv
watchdog). `scripts/make_github_issues.sh` is kept to bootstrap a fresh fork
and refuses to run when open issues already exist.

## M1 — First successful voice loop 🎙️

**Goal**: the first end-to-end voice conversation against a real Discord voice
channel, observed by a human.

- [ ] Run `python -m theo` with real `DISCORD_TOKEN` + `NVIDIA_API_KEY`
- [ ] `/join` a voice channel, say "Theo, who's here?" and get a spoken answer
- [ ] Verify per-user unlock window (180 s) refreshes on activity
- [ ] Measure round-trip latency (STT → LLM first token → TTS first audio)
- [ ] Record CPU + RAM usage during a 5-minute conversation
- [ ] Log any crash/traceback and fix the glue code

**Exit**: 10 consecutive question-answer turns without a restart.

## M2 — Tool polish 🛠️

- [ ] Exercise every registered tool over voice (who's in the channel, time, …)
- [ ] Confirm the LLM describes tool failures usefully (registry returns strings)
- [ ] Tune `NIM_MAX_TOOL_ITERATIONS` (default 4) against real calls
- [ ] Add at least 2 high-value tools from actual usage (e.g. channel topic,
      member roles, text-channel message memory)

**Exit**: tools fire reliably in natural speech, no silent failures.

## M3 — Wake word tuning 🔔

- [ ] Tune fuzzy match list (`tayo, teo, tio`) against misfires from real logs
- [ ] Consider adding keyterms for likely mishearings in moonshine
      (case-sensitive: capitalize them, see `voice/stt.py`)
- [ ] Decide `WAKE_WORD_VARIANTS` policy: permissive vs false positives
- [ ] Test unlock expiry behavior mid-conversation (180 s boundary)

**Exit**: wake word recognized in ≥ 95% of attempts in a 20-attempt test.

## M4 — Barge-in & echo hardening 🔇

- [ ] Verify barge-in stops TTS within 300 ms of user speech
- [ ] Tune `BARGE_IN_MIN_SPEECH_MS` (300) and `ECHO_GUARD_MS` (400)
- [ ] Test with speakers (bot hears itself) vs headphones
- [ ] Handle two users talking at once (utterance interleaving)

**Exit**: barge-in works on speaker output without self-trigger loops.

## M5 — openWakeWord evaluation 🗣️

- [ ] Train/evaluate an openWakeWord model for "Theo" as a cheap pre-filter
      before moonshine transcription
- [ ] Compare CPU cost: VAD-only vs OWW pre-filter at low volume
- [ ] Decide: keep text keyterm bias only, or add OWW confidence gating

**Exit**: documented decision with measurements.

## M6 — Docker packaging 📦

- [ ] Dockerfile (python:3.12-slim + ffmpeg) running CPU-only
- [ ] docker-compose with `.env` pass-through
- [ ] CI: import-check job (`python -c "import theo"`) on push
- [ ] Document deploy on a 2-core VPS

**Exit**: `docker compose up` produces a joinable bot.

## M7 — Roles, tools and room awareness (done on `feature/voice-categories-roles`)

- [x] Voice catalog categorised by gender / language / country (`/tts browse`)
- [x] Tools to change voice and style, leave the call, reset memory, set wake mode
- [x] Discord role -> access level mapping (`/access`), enforced for commands and tools
- [x] Addressee detection in busy channels, `<silent>` replies, room context log
- [ ] Try it live: tune `FOLLOW_UP_S`, check false "ignore" cases from real logs
- [ ] Per-user voice preferences (each person hears their own voice choice)
- [ ] Speaker-change detection inside one long utterance (VAD merges overlapping talkers)

## M8 — Memory, personality, Discord actions, HUD (done)
Memory with relationships, guarded Discord action tools, HUD page. Done in 0.3: internet search, desk HUD, free-time loop. Next: Discord Activity wrapper, better local tool-capable fallback model, Ollama embeddings, per-user voice preferences.
