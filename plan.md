# Plan: from linear bot to a living workspace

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
