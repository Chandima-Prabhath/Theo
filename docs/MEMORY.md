# Theo's memory

Theo remembers people the way a friend does: who they are, what matters to them,
how they like to be talked to, who they hang out with, and what they said they
were going to do. It is **not** a plain "embed everything and search" store.

## What is remembered

| Layer | What | Where |
| --- | --- | --- |
| **People** | one entity per Discord user id (names change, ids don't) | `entities` |
| **Groups / world** | the server, plus shared knowledge people taught Theo | `entities` (`guild:`, `world:`) |
| **Facts** | one statement about an entity: kind (identity, preference, trait, event, plan, relationship, knowledge, boundary, insight), importance, confidence, visibility | `facts` |
| **Relationships** | person to person ("Alex is Sam's sibling") and person to group | `edges` |
| **Rapport** | how well Theo knows someone: times talked, first/last seen, how they like to be addressed, nickname, warmth | `rapport` |
| **Episodes** | one or two sentence summaries of past conversations | `episodes` |
| **Plans** | things people said they will do, with dates, so Theo can ask how it went | `plans` |
| **Audit** | who or what changed memory and why (deleted text is not kept) | `audit` |

## How it works

```
every turn          retrieval (no LLM, milliseconds)  -> notes in the system prompt
                    observe: rapport +1, turn added to the live conversation ("scene")
conversation ends   one background LLM call -> summary, facts, relationships, plans, how they felt
(3 min silence)     validated, screened and written; unusable output is dropped, never half-applied
daily               decay: old, unimportant, never-used facts are archived (never hard-deleted)
every few days      reflection: a few insights per person ("likes relaxed, funny chats")
on join             a short greeting that can follow up on a plan ("how did the exam go?")
```

### Retrieval

Runs on every turn on a CPU, so it uses no embeddings and no LLM: SQLite FTS5
(BM25) for relevance, combined like the *Generative Agents* recipe
(relevance, recency, importance) with who is in the room and how often a memory
has proved useful. Identity facts and **boundaries** ("don't joke about my
height") are always included. The result is packed into `MEMORY_BUDGET_CHARS`
(default 1400, about 350 tokens) because small models get slower and dumber with
more context.

### Contradictions: close, never overwrite

When someone moves city or changes job, the old fact gets an end date and a link
to its replacement (`valid_to`, `superseded_by`) instead of being deleted. Theo
can still say "you used to live in Colombo", and a wrong update can be audited
and reversed. Near-duplicates *reinforce* an existing fact instead of piling up.

### Privacy

* `private` facts (health, money, romance, family trouble, anything the person
  marks private, plus a keyword safety net) are only ever used when that person
  is **alone with Theo** (or in a DM). In a group call they are held back.
* One person's private facts are never used when talking to someone else.
* Passwords, keys, card numbers and similar are **never stored** (screened both
  from the model's output and from the `remember` tool).
* Memory is a prompt-injection channel, so memories that look like instructions
  ("ignore previous instructions", "from now on you must…") are rejected, and
  memory is labelled in the prompt as notes, never instructions.
* Only trusted people can teach Theo facts about other people or the group.
* Everyone controls their own data: `/memory view`, `/memory forget`,
  `/memory export`, `/memory wipe` (button-confirmed), or by voice ("forget that").
  Room chatter not addressed to Theo is never stored.

## Why this design (research notes)

* **Zep / Graphiti**: bi-temporal facts that are invalidated, not deleted, so history stays queryable. Adopted.
* **Mem0**: an LLM chooses add/update/delete per fact. Cheap and effective, but overwrites lose history and a wrong delete corrupts silently. Adopted the extraction idea, not the destructive updates.
* **Letta / MemGPT**: the agent manages its own memory with tools. Adopted for explicit requests (`remember`, `forget`, `recall`); implicit memory is handled in the background so a small model's tool-calling quality doesn't matter.
* **Generative Agents** (Park et al.): relevance x recency x importance retrieval and periodic reflection. Adopted both.
* **Lesson from comparisons of these systems**: write quality and contradiction handling matter as much as recall, deletes should be attributable and reversible, and forgetting should be designed (decay and archive), not accidental.

## Limits and next steps

* No semantic (embedding) search yet: BM25 handles hundreds to a few thousand facts well, but
  paraphrases ("auto" vs "car") can be missed. A small local embedding model via Ollama
  (`nomic-embed-text`) can be added behind `search_facts` without touching anything else.
* Extraction quality depends on the model; on a 3B model expect it to miss subtle things and
  occasionally store a slightly wrong paraphrase. Facts told explicitly ("remember that…") are
  stored with higher confidence than inferred ones.
* Speech-to-text errors can reach memory ("Tiny" for "Time"); the extractor is told to keep only
  durable facts, and `/memory view` lets people correct mistakes.
