# PLAN: Theo’s Virtual Computer (Final Executable Spec)

> **Status: all phases implemented** on `feature/virtual-computer` (one commit per phase).
> Deviations from the spec, on purpose:
> - The pacer is thread-safe and blocking (the LLM client runs in worker threads) instead of `asyncio.Lock`; TPM is a true sliding 60 s window rather than a bucket that resets.
> - Backoff looks at the median of the newest 4 latencies (10 are kept for telemetry): the spec's own test sequences only trip/clear with a short window.
> - `pacer_state` stores TEXT values (JSON for the windows) in `pacer_state.db`; the file is separate from `theo_life.db`.
> - Fuel/epoch limits run in-process by default; `VM_ISOLATE=1` runs each program in a child process that is killed on timeout.
> - Javy is pinned to v9.1.0 (sha256 in `theo/computer/javy.sha256`); the real-compiler test skips until `scripts/fetch_javy.sh` has been run. The JS prelude/flags (`-J javy-stream-io -J text-encoding`, overridable with `JAVY_BUILD_ARGS`) could not be run against the real binary in the build sandbox.
> - Open questions: streaming `usage` parity is unverified (the client falls back to the estimate when `usage` is absent); tiktoken is optional (falls back to chars/3.6 with a learned multiplier).

## Goal
Give Theo a real, persistent, capability-scoped virtual computer she can own: files, versions, execution, and continuity across idle cycles. Built for NVIDIA Nim free-tier with **empirically measured limits** (216 RPM hard cap, ~11,000 TPM sustained soft limit). Guardrails are resource/blast-radius limits, not capability starvation. Freedom inside a room.

## Principles
-   **Backend-first.** The computer lives on the Oracle VM where she runs; the HUD is a view.
-   **Pacing is a loop primitive.** Rate limits are a scheduled resource. Soft-throttle detection (latency-based) is as critical as hard 429 handling.
-   **Text-only LLM interaction.** No native audio/image multimodality. STT remains external; media payloads are refused early to preserve rate budget.
-   **Don’t rebuild what exists.** Reuse `ObservedRegistry`, `URGE_TOOLS`, `Desk`, passport auth, guild scoping, budgets.
-   **Source-to-execution.** Ship Javy JS→wasm lane so she writes JS and runs it without a toolchain on the VM.
-   **Git is the snapshot store.** `/srv/theo/workspace` + git = FS + diffs + replay. No custom VFS layer.
-   **Anti-repeat exemption for continuation.** Without this, the boredom thermostat kills multi-day projects structurally.
-   **Close the CSP hole.** Parent `img-src https:` lets srcdoc frames beacon data out despite `connect-src 'self'`.
-   **No auto-resume on truncation.** Silent resume corrupts reasoning. End episodes cleanly with handoff reflections.
-   **Empirical calibration over assumptions.** All pacer buckets derived from probe data, not documentation guesses.

---

## Phase 0 — LLM Client Stability Layer (BLOCKS EVERYTHING)

*Why first:* Every subsequent phase generates more tool calls. At ~11k TPM sustained limit with soft throttling, pacing must be correct before adding compute surface. Probes proved: headers absent, soft throttle at ~12.8k cumulative tokens, timeout-as-signal.

### Files to Create/Modify
-   `theo/llm/pacer.py` (new)
-   `theo/llm/client.py` → refactor to use pacer
-   `theo/voice/session.py` → refuse non-text payloads early
-   `theo/llm/loop.py` → integrate pacer + episode TPM budgeting
-   `theo/pacer_state.db` (SQLite, auto-created)

### Pacer Design (Soft-Limit Aware, Headerless)
```python
class LLMPacer:
    """
    Dual-constraint pacer calibrated from empirical probes:
    - Hard RPM: 180/min (safe margin below measured 216)
    - Sustained TPM: 11,000/60s (below soft-throttle trigger at 12.8k)
    - Soft-limit detector: rolling median latency >4s → backoff
    - Timeout treated as implicit 429 (log + state update + backoff)
    - Pre-send token estimation via tiktoken + system prompt cache
    - Post-call reconciliation using actual usage.total_tokens
    - State persisted in SQLite across restarts
    - Concurrent-safe via asyncio.Lock
    """
```

#### Calibrated Buckets (From Empirical Probes)
| Bucket | Limit | Rationale |
| :--- | :--- | :--- |
| RPM (hard) | 180/min | Measured 216 RPM ceiling; 17% safety margin |
| TPM (sustained) | 11,000/60s | Plateau observed during requests 8–17; below 12.8k soft-trigger |
| Latency backoff threshold | 4.0s median | Requests 8+ showed latency climb from 3s → 8s before timeout |
| Latency recovery threshold | 3.0s median | Return to normal operation baseline |
| Token cost per realistic call | ~754 | Measured with 1,500-token prompt + 256 max_tokens |
| Episode TPM budget | 9,000 | Leaves 2k headroom for reflection + unexpected tool calls |

#### Critical Implementation Rules
1.  **Rolling latency window**: Track last 10 call latencies. If median >4s, enter backoff (sleep 2–5s jittered before next send). Reset when median <3s.
2.  **Pre-send check order**:
    -   First: Is rolling latency high? → Sleep (soft throttle active).
    -   Second: Will this call exceed TPM bucket? → Sleep until reset.
    -   Third: Will this call exceed RPM bucket? → Sleep until reset.
3.  **Timeout handling**: Treat `ReadTimeout` / `ConnectTimeout` as implicit 429. Log it, reduce TPM budget by estimated tokens of failed call, enter backoff. Do NOT retry immediately.
4.  **Post-call reconciliation**: Always use `usage.total_tokens` from response body (confirmed present in probes). Never trust pre-send estimate for consumption tracking.
5.  **Persistence schema** (SQLite):
    ```sql
    CREATE TABLE IF NOT EXISTS pacer_state (
        key TEXT PRIMARY KEY,
        value REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    -- Keys: rpm_remaining, tpm_remaining, rpm_reset_at, tpm_reset_at,
    --        latency_window_json, last_timeout_at, boot_time
    ```
6.  **Jittered sleep on top of bucket math**: `sleep(base + random(0, base*0.3))`. Prevents thundering herd after reset.
7.  **Backpressure propagation**: When pacer sleeps >2s OR latency backoff active, emit `hud.toast("Thinking… (rate-limited)")`. HUD reflects reality.
8.  **Media payload refusal**: In `client.py`, detect non-text payloads BEFORE sending. Return polite refusal (“I can only process text right now”) without consuming RPM/TPM. Log refusal for monitoring.

#### What This Does NOT Do
-   ❌ Auto-resume truncated responses (corrupts reasoning chains)
-   ❌ Fixed inter-call delays (wastes capacity when headroom exists)
-   ❌ Retry-with-backoff as primary strategy (reactive, not proactive)
-   ❌ Route non-text media to API (burns RPM on guaranteed failures)
-   ❌ Treat pacing as client-layer only (shapes entire agent loop)
-   ❌ Trust documentation limits over empirical measurement
-   ❌ Ignore latency as a rate-limit signal

### Graceful Degradation Under Rate Pressure
-   Episode wall-clock cap: **45 seconds** including pacing delays.
-   If cumulative pacing sleep >30s mid-episode → end cleanly with handoff reflection noting “paused due to rate budget”.
-   If TPM budget exhausted mid-episode → end cleanly. Next episode picks up via `continue` urge.
-   **Never silently retry-and-append.** Log truncation/timeout as anomaly; alert owner via HUD debug panel.

### Tests
-   `tests/test_pacer.py`:
    -   Bucket math with calibrated values (180 RPM / 11k TPM)
    -   Soft-limit detector: inject latency sequence [2,2,3,4,5,6,7] → verify backoff triggers at median >4s
    -   Recovery: inject [7,6,5,4,3,2,2] → verify backoff clears at median <3s
    -   Timeout handling: mock ReadTimeout → verify state update + backoff + no immediate retry
    -   Concurrent lock safety: 10 async tasks racing acquire()
    -   Persistence: state survives simulated restart
    -   Media refusal: verify no API call made, polite message returned
-   Integration test: replay probe’s latency curve; verify pacer enters backoff at request #8 equivalent and avoids timeout.

---

## Phase 1 — Workspace + Git

*Unblocked by Phase 0. Pacer makes multi-tool episodes safe within 11k TPM budget.*

### Files to Create
-   `theo/computer/__init__.py`
-   `theo/computer/workspace.py`
    -   Root jail: `Path.resolve()` + `is_relative_to(root)`; reject symlinks and `..`.
    -   Ops: `list / read / write / append / delete / move`.
    -   Per-file cap (256 KB), total cap (50 MB), inode cap.
    -   `snapshot(reason, metadata)` → `git add -A && git commit` with structured message including pacing metadata.
    -   `log(n)`, `diff(rev_a, rev_b, path?)`, `file_at(rev, path)`.
    -   Window↔file binding: store `path` in win dict; render from file.
-   Seed `/srv/theo/workspace/README.md` on first boot: short manual in her voice explaining the machine, `/projects/`, `/notes/`, `/scratch/`, how to run code.
-   `tests/test_workspace.py`: jail escape, symlink, `..`, absolute paths, quota enforcement, commit-per-call, diff/log correctness.

### Config
-   New env: `WORKSPACE_PATH=/srv/theo/workspace`, `WORKSPACE_FILE_CAP=262144`, `WORKSPACE_TOTAL_CAP=52428800`.
-   Add to `.env.example`.

### Integration
-   Call `workspace.snapshot()` at end of `LifeLoop.live()` with `urge`, `used_tools`, `reflection[:200]`, pacing metadata as commit message.
-   Single funnel; one hook gives entire idle-life timeline.

---

## Phase 2 — Continue Urge + Anti-Repeat Exemption

### Patches
-   `theo/life/drives.py`: add `"continue"` weight alongside `build/explore/reflect`.
-   `theo/life/agent.py`:
    -   `URGE_TOOLS["continue"] = {"fs_list","fs_read","fs_write","fs_append","run_js","run_wasm","computer_log"}`.
    -   `URGE_TASKS["continue"] = "Continue your open project: {seed}"`.
    -   `_seed()` for `continue`: pick most-recently-touched file under `/projects/`; if none, fall back to `build`.
    -   **Exempt** `continue` episodes from:
        -   `recent_seen("seed", …, hours=24*14)` avoid-list.
        -   `similar(reflection, old) >= 0.6` drop in `live()`.
        -   `ObservedRegistry._repeat()` search/URL dedupe when query references active project path.
    -   **Pacer-aware:** `continue` gets 10% TPM headroom (12,100 vs 11,000) when mid-edit on active project file. Cap at 2 consecutive boosted episodes; decay halves after each use, resets after non-continue episode completes. Prevents starvation.
-   Episode-level TPM budget from pacer’s available capacity (default 9,000). If remaining < estimated cost of next tool call + reflection, end episode early with coherent handoff. No truncation.

### Tests
-   `tests/test_continue_urge.py`: exemption paths fire correctly; non-continue urges still filtered; priority boost caps and decays; early termination produces valid reflection + handoff; pacer integration doesn’t starve other urges; TPM headroom applied only during active project edit.

---

## Phase 3 — VM (Wasm Compute)

### Files to Create
-   `theo/computer/vm.py`
    -   Backend: `wasmtime` (Python). Configurable fuel, epoch deadline, memory pages.
    -   WASI Preview 1: preopen `/work` → current project dir, `/scratch` → ephemeral. No env. No sockets (egress denied by default).
    -   Stdout/stderr ring-buffer caps.
    -   Two lanes:
        -   `run_wasm(path_or_bytes, args=None, stdin=None)` — full WASI.
        -   `run_js(source, stdin_text=None, files=None)` — compile via Javy (`javy build - -o /tmp/out.wasm` reading source from stdin), then run. Host injects tiny prelude: reads `{files, argv}` JSON from stdin, writes `{files, log, exit}` JSON to stdout. Host applies returned `files` back into jail with quota checks. Gives real file I/O from JS without WASI fs in image.
    -   Watchdog: context deadline + `store.set_epoch_deadline()` + background ticker calling `engine.increment_epoch()`. Hard-kill fallback: optional subprocess mode (`python -m theo.computer.vm_worker`) for OS SIGKILL. Security isolation only; pacing happens at API boundary, not here.
-   `theo/computer/images/` + `scripts/fetch_javy.sh`: downloads correct Javy release for host arch (aarch64/x86_64). Pin sha256; verify on download. Document manual build fallback. Do NOT vendor binary in repo.
-   `theo/computer/tools.py`: register `run_js`, `run_wasm`, `computer_log`, `computer_snapshot`, `computer_status`. Wire into `ObservedRegistry` for budget accounting. **VM runs acquire pacer TPM budget before execution.** Estimated cost = compilation tokens (JS) + expected runtime tokens (stdout/stderr size heuristic). If insufficient, return `{status: "deferred", reason: "tpm_budget"}`. Agent sees normal result, reflects “I’ll run this later.” No crash.

### Tests
-   `tests/test_vm.py`:
    -   WAT module printing “hi” via `fd_write` → stdout captured.
    -   Infinite-loop WAT → fuel/epoch exhaustion returns timeout, no hang.
    -   Memory-hog WAT → memory limit triggers trap.
    -   JS lane: `console.log("x")` → stdout contains “x”.
    -   JS lane with `files={"a.txt":"hi"}` → program reads/echoes → host writes back into jail.
    -   No env vars visible inside guest.
    -   Pacer integration: deferred execution returns correct status; TPM budget acquisition blocks when exhausted.

---

## Phase 4 — HUD Wiring

### Security Fix (Do Immediately)
-   In `theo/hud/static/blocks.js` `html:` renderer, prepend to `b.html`:
    ```html
    <meta http-equiv="Content-Security-Policy"
     content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline';
              img-src data: blob:; connect-src 'none'; frame-src 'none'; base-uri 'none'">
    ```
-   Closes image-beacon exfil through inherited parent CSP (`img-src https:` in parent policy).

### Endpoints (Reuse Existing Auth)
-   `GET /api/fs/tree?path=` — `session_of` + `scope()` + MEMBER.
-   `GET /api/fs/file?path=&rev=` — same.
-   `GET /api/fs/diff?a=&b=&path=` — same.
-   `POST /api/fs/write` — MEMBER; body `{path, content}`.
-   WS command `{"type":"fs", ...}` gated at MEMBER; promote-to-public in `ADMIN_ACTIONS`.

### UI
-   Files pane on radial dial (or Ctrl+K switcher).
-   Window `path` binding: `hud_compose(..., path="/projects/x/app.html")` renders from file; edits via `fs_write` refresh window.
-   Telemetry badges show pacer state: `⚡ 142/180 rpm | 📊 8.2k/11k tpm | ⏱️ 2.8s avg`. Amber pulse when avg latency >3s or any bucket <20%. Red when avg >4s (soft throttle active) or TPM exhausted. `(est)` suffix when post-call reconciliation pending.
-   File last-modified includes “edited during rate-limited episode” flag. Diff viewer shows pacing-caused early terminations as dashed boundaries.

---

## Phase 5 — Promotion Boundary

-   Files stay in `/projects/` (sandbox).
-   Admin-only `promote` action copies to `/public/` (host-served) after optional diff review.
-   Add to `ADMIN_ACTIONS` in `server.py`; surface in HUD as “Promote” button visible only to OWNER.

---

## Risks & Mitigations

| Risk | Mitigation |
| :--- | :--- |
| Nim soft-throttle behavior changes | Latency detector adapts dynamically; log all backoff events; alert on sustained >4s median. |
| Token estimation drift | Rolling calibration: track actual vs estimated per call; adjust multiplier weekly. Alert if drift >15%. |
| Pacer sleep makes episodes feel sluggish | Backpressure toast + HUD latency badge. User perceives honesty, not hang. Graceful degradation at 30s cumulative sleep. |
| Timeout misclassified as transient error | Explicit timeout-as-429 handler; never retry without backoff; log separately from network errors. |
| Continue-urge TPM boost causes starvation | Hard cap (2 consecutive) + decay (halves per use, resets after non-continue episode). |
| Git bloat from frequent commits | Periodic `git gc --aggressive`; cap history retention; squash old snapshots. Commit messages include pacing metadata for forensics. |
| Javy binary supply-chain | Pin sha256 in fetch script; verify on download; document manual build fallback. |
| Window↔file binding breaks on rename/move | Store content hash alongside path; reconcile on load. |
| SQLite pacer state corruption | WAL mode; atomic updates; backup on startup; fallback to conservative defaults if corrupt. |
| Non-text payloads accidentally sent | Refusal stub tested in unit tests; log all refusals; monitor for patterns indicating prompt injection attempts. |

---

## Success Criteria

-   Zero 429s AND zero timeouts under normal autonomous load for 7 consecutive days (verified via logs).
-   Episodes end coherently under rate pressure (no truncation, valid handoff reflections, graceful degradation triggers correctly).
-   Theo completes a multi-step project (`/projects/audio-visualizer/`) across ≥3 idle cycles without rate-limit-induced abandonment.
-   HUD accurately reflects pacer state (latency + TPM + RPM); owner can diagnose rate issues from badges alone.
-   VM runs are TPM-budgeted; deferred executions appear as intentional agent choices, not failures.
-   CSP hole closed; no image-beacon exfil possible from html-block iframes.
-   Continue urge reliably resumes most recent project; anti-repeat exemption works without starving other urges.
-   Non-text payloads refused instantly without consuming API budget.

---

## Open Questions (Resolve Before Coding)

1.  **Verify `usage.total_tokens` field name** in your actual streaming responses (probes showed it in non-streaming; confirm streaming parity).
2.  **Javy release SHA256** for linux-aarch64 and linux-x86_64. Pin before writing fetch script.
3.  **Should pacer state persist across restarts?** Yes (SQLite-backed) — confirmed necessary since no headers to restore window state. Decide table location (`theo/pacer_state.db` vs existing `theo_life.db`).
4.  **Token estimation library**: tiktoken (OpenAI) vs Nim’s tokenizer? Tiktoken may underestimate for Nemotron. Test with 10 real prompts; calibrate multiplier.
5.  **Latency backoff thresholds**: 4s/3s derived from probe. Re-calibrate after 48h of production data; Nim’s free-tier behavior may shift.

---

## What This Deliberately Does NOT Do

-   ❌ Auto-resume truncated responses
-   ❌ Fixed inter-call delays
-   ❌ Retry-with-backoff as primary strategy
-   ❌ Route non-text media to API
-   ❌ Treat pacing as client-layer only
-   ❌ Vendor Javy binary in repo
-   ❌ Trust documentation limits over empirical measurement
-   ❌ Ignore latency as a rate-limit signal
-   ❌ Allow silent fallback without logging/alerting
-   ❌ Let continue-urge TPM boost run unbounded
-   ❌ Implement native audio/image multimodality (out of scope; STT sufficient)

---

# Earlier plan (completed): global workspace, sleep, curiosity

## Plan: from linear bot to a living workspace

Status: all four steps built (board and selector; sleep and working memory; curiosity gaps and boredom; quiet thoughts). Next: judge by real conversations. Branch: `feature/desk-web-life`.

## Why

Theo today is a pipeline: speech comes in, memory is looked up, the model answers. Her free time (`theo/life`) is a
separate loop that doesn't talk to the conversation, the memory or the desk except through prompts we paste
together by hand. Symptoms we have already seen:

- she repeats herself (journal, searches, openers) because nothing tracks "what is already on her mind";
- she brings up hobbies at random, because interests are dumped into every prompt;
- she starts conversations rarely and generically, because nothing decides *what is worth saying*;
- her memory only grows (near-duplicate interests, trivia) because nothing tidies it.

The idea (from the Gemini chat, boiled down): independent parts write to one shared **board**, a **selector** picks
what matters right now, and a **speaker** turns the winner into natural speech. Thinking stays internal and
messy; only the winner is voiced.

## What we already have (do not rebuild)

| Piece | Where | Note |
|---|---|---|
| Long-term memory with entities, facts, edges, episodes, rapport, plans | `theo/memory/` | already tri-partite in spirit; scene consolidation after each conversation (`consolidate.py`) |
| Drives (energy, curiosity, social) and urges | `theo/life/drives.py` | crude "motivation" |
| Free-time episodes with a repeat guard (`seen` table, similarity checks) | `theo/life/agent.py` | a primitive boredom check |
| Conversation starters on lulls, with back-off | `LifeLoop.maybe_start_chat` | picks a "move" at random |
| Event bus to the HUD, debug stream | `theo/hud/bus.py` | can carry the board |
| Spoken-reply shaping | `theo/voice/spoken.py` | the "speaker" end of the pipe |

## Target shape

```
 sources (write)                 board                 selector            speaker
 memory spark ─┐
 thought chain ├─►  scored, expiring  ─►  top 1-3, per  ─►  prompt block   ─► reply / starter / desk
 curiosity gap ┤     notes (SQLite)       situation         <on_my_mind>      (voice_shape etc.)
 conversation ─┤
 desk / events ┘
```

Rules that keep it from becoming noise or an API bill:

1. Every note has `source, kind, text, salience 0..1, created, expires, used, refs`. Notes expire (minutes for
   passing thoughts, days for goals/questions). Nothing lives forever by default.
2. The selector is cheap: a rule-based score (salience, freshness, relevance to the current topic by word overlap,
   "not used recently"), not a model call. A model scores a note only once, when it is written.
3. Anything injected into a prompt goes in one labelled block: *"background, only use it if it fits what they just
   said; never announce it"*. A note that was voiced is marked `used` and cools down.
4. Hard budgets: thoughts per hour, hops per chain (max 3), tokens per thought. Free NVIDIA tier stays safe.
5. Fully inspectable: the board is a view on the HUD (Mind tab) and a stream in the Debug console.

## Steps

Each step is shippable on its own, has tests, and gets checked against a real transcript before the next starts.

### Step 1: the board and the selector (done)

- `theo/life/board.py`: `Board` (SQLite table `notes` in `theo_life.db`), `post()`, `top(context, n)`, `mark_used()`,
  `sweep()` (expire, merge near-duplicates with the existing `similar()`), `snapshot()` for the HUD.
- Writers (first batch): journal reflections, interests found, goals, "things to tell people" (`tells`), memory
  facts surfaced at greeting, the last desk action. Replace the ad-hoc `inner_block()` text with
  `board.top(...)` rendered as the `<on_my_mind>` block.
- Readers: voice prompt (max 2 notes, only when relevant to the topic), conversation starters (pick the
  highest-scoring unused note instead of a random "move"), greeting.
- HUD: Mind tab shows the board (salience bars, source, age, used); Debug stream gets `board` events.
- Tests: expiry, dedupe, relevance ranking, "used" cooldown, prompt block never exceeds N notes, no note voiced
  twice.
- Done when: starters and greetings are driven by board notes and a transcript shows no unprompted hobby talk.

### Step 2: memory layers and "sleep" (done)

- Keep `theo/memory` as long-term store. Add a small **working memory** (the current topic, last few things said,
  open questions) that is rebuilt each turn and written to the board.
- `theo/life/sleep.py`: an idle job (no listeners for N minutes, once per day max) that:
  merges near-duplicate interests and facts, decays unused edges/notes, turns repeated episodes into one summary
  fact, drops stale trivia, and writes a one-paragraph "what I learned today" note. Never deletes user-stated facts
  without the existing contradiction/close rules.
- Strict audit log through the existing `audit` table; dry-run mode that only reports to Debug.
- Tests on synthetic stores (duplicates merged, user facts untouched, idempotent).

### Step 3: curiosity from gaps (done)

- A **gap queue**: when she fails to answer, hears an unknown word or name, gets corrected, or a search comes back
  empty, post a `gap` note ("what is a memory network, exactly?").
- Free-time episodes pick from open gaps first (instead of random seeds); an answer closes the gap and posts a
  `finding` note, which the selector can offer later as "I looked into that thing you mentioned".
- Boredom thermostat: track similarity of the last K notes/episodes; when it is high, raise temperature and force
  a weakly related seed (random low-activation entity from memory).
- Tests: gap created from an unanswered question, closed by an episode, never re-opened for the same topic.

### Step 4: quiet thoughts (optional, only if steps 1 to 3 feel good) (done)

- Background thought chain: pick a board note or weakly active memory entity, ask for one tangent or question,
  up to 3 hops, then stop. One cheap scoring call per thought (novelty, usefulness, 0 to 1). Only the top thought
  per tick is posted; everything else is dropped.
- Cooldowns, per-hour cap, and a global kill switch (`/life thoughts off`).

## Explicitly not doing (for now)

- A full multi-agent swarm (generator, critic, arbiter) per tick: too many model calls for the free tier.
- Active-inference maths, a heavy knowledge graph with spreading activation: the existing entities/edges tables plus
  word-overlap relevance cover the need. Revisit only if retrieval proves too weak.
- Treating the "2026 Global Workspace Agents" details in the chat as established; we use the idea, not the claims.

## How we will know it works

Judge by conversations, not module count. Replay the transcripts that exposed problems and check:

- no invented human routine, no hobby dumps, openers vary;
- when she starts a conversation, it refers to something real (a remembered plan, a finding, the last topic);
- after a week the board and memory stay small (sleep job keeps counts bounded);
- Debug console explains any unprompted line: which note, which score.

## Risks

- **Prompt bleeding:** injected notes make the model mention them. Mitigation: at most 2 notes, labelled
  background, relevance gate, `used` cooldown.
- **Token/API cost:** budgets above; board scoring at write time only.
- **Over-engineering:** each step must visibly improve a transcript or it gets cut.
- **Privacy:** board notes derived from memory follow the same private/guild scoping as `context_for`;
  notes are tagged with who they are about and never voiced to a room that person is not in.

## Order of work

1. Step 1 (board + selector + HUD view), then review on a real call.
2. Step 2 (working memory + sleep), dry-run first.
3. Step 3 (gap queue + thermostat).
4. Step 4 only if wanted.

Docs touched along the way: `README.md` (Mind tab, commands), `docs/ARCHITECTURE.md`, `docs/MEMORY.md`,
`CHANGELOG.md`, `.env.example`.

## What was actually built (for the record)

- Step 2: `life/sleep.py` (merge duplicate interests, fade old ones, drop repeated journal entries, prune bookkeeping,
  one "lately I've been looking into" note) touching only her own records, never the memory about people; runs
  once a day when nobody is in a call and she has been idle (`LIFE_SLEEP*`), or `/life sleep [dry_run]`.
  Working memory = short-lived `topic` notes written after each turn.
- Step 3: `gaps` table; unanswered factual questions become gaps (never re-opened); explore picks a gap first
  and closes it with a `finding` note; `curiosity.boredom()` makes her jump to an old interest or a fresh seed
  when recent entries are too alike. `/life gaps`.
- Step 4: `life/thoughts.py`, at most 3 hops, one scored call per hop, only good thoughts posted, hourly cap
  (`LIFE_THOUGHTS_PER_HOUR`), `/life thoughts on|off|now`. Temperature rises with boredom for these thoughts only;
  full free-time episodes still run at the normal temperature.
