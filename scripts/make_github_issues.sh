#!/usr/bin/env bash
# Create the Theo roadmap issues on GitHub in one shot.
#
# Usage (on your own machine, inside the cloned repo, with gh installed):
#   gh auth login
#   bash scripts/make_github_issues.sh
#
# NOTE: the roadmap issues on Chandima-Prabhath/Theo were already created on
# 2026-12-19 (issues #1-#8). Re-running this script here would duplicate M1-M6;
# the guard below refuses to run when open issues exist. It is kept for
# bootstrapping a fresh fork (override with FORCE_BOOTSTRAP=1).
#
# Issue bodies mirror docs/ROADMAP.md (kept in sync by hand).

set -euo pipefail

REPO="Chandima-Prabhath/Theo"

# --- guard: refuse to duplicate an existing roadmap ---------------------
OPEN_ISSUES="$(gh issue list -R "$REPO" --state open --limit 1 --json number --jq 'length')"
if [ "$OPEN_ISSUES" != "0" ] && [ "${FORCE_BOOTSTRAP:-0}" != "1" ]; then
  echo "Refusing: $REPO already has open issues (roadmap bootstrapped 2026-12-19)." >&2
  echo "Set FORCE_BOOTSTRAP=1 to create the 6 milestone issues anyway." >&2
  exit 1
fi

# --- labels (safe to re-run; failures ignored if they already exist) ----
gh label create -R "$REPO" milestone --description "Milestone on the docs/ROADMAP.md plan" --color 0E8A16 2>/dev/null || true
gh label create -R "$REPO" m1 --color D93F0B 2>/dev/null || true
gh label create -R "$REPO" m2 --color 1D76DB 2>/dev/null || true
gh label create -R "$REPO" m3 --color FBCA04 2>/dev/null || true
gh label create -R "$REPO" m4 --color 5319E7 2>/dev/null || true
gh label create -R "$REPO" m5 --color 0075CA 2>/dev/null || true
gh label create -R "$REPO" m6 --color 207DE5 2>/dev/null || true

make_issue() {
  # $1 = title, $2 = labels (comma-separated), $3 = body file
  gh issue create -R "$REPO" --title "$1" --label "$2" --body-file "$3"
}

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# --- M1 ---------------------------------------------------------------
cat > "$TMP/m1.md" <<'ISSUE'
## Goal
First end-to-end voice conversation on a real Discord voice channel, observed by a human.

## Checklist
- [ ] Run `python -m theo` with real `DISCORD_TOKEN` + `NVIDIA_API_KEY`
- [ ] `/join` a voice channel, say "Theo, who's here?" and get a spoken answer
- [ ] Verify the per-user unlock window (180 s) refreshes on activity
- [ ] Measure round-trip latency (STT -> LLM first token -> TTS first audio)
- [ ] Record CPU + RAM usage during a 5-minute conversation
- [ ] Log any crash/traceback and fix the glue code

## Exit criteria
10 consecutive question-answer turns without a restart.
ISSUE

# --- M2 ---------------------------------------------------------------
cat > "$TMP/m2.md" <<'ISSUE'
## Goal
All registered LLM tools fire reliably over voice; failures are spoken usefully.

## Checklist
- [ ] Exercise every registered tool over voice (who's in the channel, time, ...)
- [ ] Confirm the LLM describes tool failures usefully (registry returns strings)
- [ ] Tune `NIM_MAX_TOOL_ITERATIONS` (default 4) against real calls
- [ ] Add at least 2 high-value tools from actual usage (e.g. channel topic, member roles, text-channel message memory)

## Exit criteria
Tools fire reliably in natural speech, no silent failures.
ISSUE

# --- M3 ---------------------------------------------------------------
cat > "$TMP/m3.md" <<'ISSUE'
## Goal
Wake word "Theo" recognized reliably without false positives.

## Checklist
- [ ] Tune fuzzy match list (`tayo, teo, tio`) against misfires from real logs
- [ ] Consider adding keyterms for likely mishearings in moonshine (case-sensitive: capitalize them, see `voice/stt.py`)
- [ ] Decide `WAKE_WORD_VARIANTS` policy: permissive vs false positives
- [ ] Test unlock expiry behavior mid-conversation (180 s boundary)

## Exit criteria
Wake word recognized in >= 95% of attempts in a 20-attempt test.
ISSUE

# --- M4 ---------------------------------------------------------------
cat > "$TMP/m4.md" <<'ISSUE'
## Goal
Barge-in stops TTS within 300 ms of user speech; no self-trigger loops on speakers.

## Checklist
- [ ] Verify barge-in stops TTS within 300 ms of user speech
- [ ] Tune `BARGE_IN_MIN_SPEECH_MS` (300) and `ECHO_GUARD_MS` (400)
- [ ] Test with speakers (bot hears itself) vs headphones
- [ ] Handle two users talking at once (utterance interleaving)

## Exit criteria
Barge-in works on speaker output without self-trigger loops.
ISSUE

# --- M5 ---------------------------------------------------------------
cat > "$TMP/m5.md" <<'ISSUE'
## Goal
Decide, with measurements, whether openWakeWord adds value as a pre-filter.

## Checklist
- [ ] Train/evaluate an openWakeWord model for "Theo" as a cheap pre-filter before moonshine transcription
- [ ] Compare CPU cost: VAD-only vs OWW pre-filter at low volume
- [ ] Decide: keep text keyterm bias only, or add OWW confidence gating

## Exit criteria
Documented decision with measurements.
ISSUE

# --- M6 ---------------------------------------------------------------
cat > "$TMP/m6.md" <<'ISSUE'
## Goal
`docker compose up` produces a joinable bot on a 2-core VPS.

## Checklist
- [ ] Dockerfile (python:3.12-slim + ffmpeg) running CPU-only
- [ ] docker-compose with `.env` pass-through
- [ ] CI: import-check job (`python -c "import theo"`) on push
- [ ] Document deploy on a 2-core VPS

## Exit criteria
`docker compose up` produces a joinable bot.
ISSUE

make_issue "M1: First successful voice loop — join a real channel and talk" "milestone,m1" "$TMP/m1.md"
make_issue "M2: Tool polish — every tool exercised over voice" "milestone,m2" "$TMP/m2.md"
make_issue "M3: Wake word tuning — fuzzy match list vs real misfires" "milestone,m3" "$TMP/m3.md"
make_issue "M4: Barge-in & echo hardening — stop TTS fast, no self-trigger loops" "milestone,m4" "$TMP/m4.md"
make_issue "M5: openWakeWord evaluation — pre-filter or keyterm bias only?" "milestone,m5" "$TMP/m5.md"
make_issue "M6: Docker packaging — compose up produces a joinable bot" "milestone,m6" "$TMP/m6.md"

echo "All 6 roadmap issues created on $REPO."
