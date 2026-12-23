# Changelog

## 0.6.0 - Theo's virtual computer

- **LLM pacer** (`theo/llm/pacer.py`): sliding RPM/TPM windows calibrated from probes (180 rpm, 11k tpm), soft-throttle detection from latency, timeouts treated as 429, real `usage` reconciliation, state in `pacer_state.db`, episode budgets (9k tokens, 45 s) that end a stretch of free time with a hand-off note, media payloads refused before they cost a request.
- **Workspace** (`theo/computer/workspace.py`): a jailed folder under git (`WORKSPACE_PATH`), per-file/total/file-count quotas, one snapshot per free-time episode with pacing metadata, `fs_*` and `computer_*` tools.
- **Continue urge**: she picks up her last project, exempt from the anti-repeat filters, with a capped, decaying 10% token boost while mid-edit.
- **VM** (`theo/computer/vm.py`): wasmtime with fuel, deadline, memory cap, no env/network; `run_wasm`, and `run_js` via a pinned Javy (`scripts/fetch_javy.sh`). Runs spend the same token budget as thinking and are deferred, not failed, when it is gone.
- **HUD**: html frames get a strict CSP (closes the image-beacon exfil), Files view with history/diff/edit, windows bound to files that follow edits and renames, owner pacing badges, owner-only promotion to `public/` served sandboxed at `/pub/`.

## 0.4.0
- HUD redesign: radial dial instead of the sidebar, animated grid with floor, scan line and cinematic vignette, spring animations (windows, views, toasts, layout moves, chart/gauge/stat reveals), six window frames (glass, neon, terminal, paper, holo, minimal), 16 new widget blocks (timer/pomodoro, weather, world clock, terminal, ticker, equalizer, radar, heatmap, rating, badge, avatars, sticky, now playing, orbit, gallery, poll) and 12 new templates (weather, focus, research, status, terminal, meeting, trip, poll, world, stickies, radar, nowplaying). `frame` option on `hud_compose`/`hud_template`/`hud_patch`.
- Sleep (daily self-tidy), curiosity gaps, boredom check and quiet thoughts; `/life sleep|thoughts|gaps`.
- The board (`theo/life/board.py`): scored, expiring notes feed her prompts, greetings and conversation starters; Mind tab shows it. Interests and journal are no longer dumped into every prompt.
- Spoken-English replies and TTS text normaliser; one engine per reply, pipelined, Phonon streaming.
- Secure HUD: one-time per-user passports, sessions, levels, admin debug console.
- HUD redesign with block library and bot layout/theme/scene tools.
- Life loop anti-repetition.

## 0.3.0
- TTS: the engine order alone decides the engine, so a saved Edge voice no longer forces Edge. `/tts voice` lists Phonon voices, `/tts status` explains the routing, Phonon WAV playback gets tempo/volume filters.
- Personality: new character prompt, fewer refusals, no inventing meaning from mis-heard speech, no repeated "leave the call?" questions; she knows her own model, engines and tools.
- HUD is now a desk: draggable windows, reader view, live frames, sandboxed playground, charts, Mind tab, type-to-Theo box.
- Free internet: `web_search` (ddgs -> DuckDuckGo HTML -> Wikipedia) and `open_page`, with an SSRF guard.
- Free time: drives, journal, interests, goals, budgeted autonomous episodes, `/life` commands and a research export.
- LLM: preferred provider keeps its normal retries before failing over.

## 0.2.0
- Voice picker by gender, language and country; roles-based access levels with auto-created roles.
- Speaker awareness: knows who is talking and who is addressed.
- LLM failover NIM -> Ollama; TTS router Phonon -> Edge.
- Human-like personality and STT-robust prompts.
- Bi-temporal SQLite memory with relationships, consolidation and privacy rules (docs/MEMORY.md).
- Guarded Discord action tools.
- HUD web screen (opt-in).
