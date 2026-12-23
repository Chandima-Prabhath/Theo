"""Rate pacing for the hosted LLM, calibrated from measured behaviour (the API sends no rate-limit headers).

What the probes showed, and what this does about it:

* a hard ceiling around 216 requests/minute            -> stay under ``rpm`` (180)
* a sustained ~11k tokens/minute before it *slows down* -> keep a sliding 60 s token window under ``tpm``
* soft throttling: latency climbs 3 s -> 8 s, then a timeout -> watch median latency and back off early
* a timeout means "you were throttled"                  -> treated like a 429: counted, backed off, never retried at once

The client is blocking (it runs in worker threads), so this pacer is thread-safe and blocks the caller
to wait. Callers ``acquire`` before a request and report ``done`` / ``failed`` after, using the real
``usage.total_tokens`` from the response rather than the estimate. State survives restarts in SQLite.

An ``Episode`` (a stretch of her free time) has its own token budget and wall-clock cap; when either
runs out the pacer raises ``EpisodeBudget`` so the episode can end cleanly with a hand-off note instead of
being cut off mid-thought.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import random
import sqlite3
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("theo.pacer")

WINDOW_S = 60.0
LAT_WINDOW = 10          # latencies kept for telemetry
LAT_JUDGE = 4            # newest latencies the backoff decision looks at (reacts within a few calls)
IDLE_RESET_S = 30.0      # no calls for this long: forget old latencies, the throttle has cooled
MEDIA_PART_TYPES = {"image_url", "input_image", "input_audio", "audio", "audio_url", "video_url", "input_video", "image"}


class PacerWouldBlock(RuntimeError):
    """The caller asked not to wait longer than ``max_wait`` and the pacer needs more."""

    def __init__(self, wait: float, reason: str) -> None:
        super().__init__(f"would wait {wait:.1f}s ({reason})")
        self.wait, self.reason = wait, reason


class EpisodeBudget(RuntimeError):
    """The current episode is out of tokens, time, or patience with the rate limit. End it cleanly."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Episode:
    """Token and time budget for one stretch of free time (45 s wall clock, 9k tokens by default)."""

    budget: int = 9000
    wall_s: float = 45.0
    sleep_cap_s: float = 30.0
    started: float = field(default_factory=time.monotonic)
    spent: int = 0
    slept: float = 0.0
    handoff: bool = False   # the closing note may always be written: it is what makes the episode coherent
    ended_for: str | None = None
    boosted: bool = False
    clock: Callable[[], float] = time.monotonic

    def left(self) -> int:
        return self.budget - self.spent

    def stop_reason(self, est: int, wait: float = 0.0) -> str | None:
        if self.handoff:
            return None
        if self.clock() - self.started + wait > self.wall_s:
            return "time"
        if self.slept + wait > self.sleep_cap_s:
            return "rate budget"
        if est > self.left():
            return "token budget"
        return None


_episode: contextvars.ContextVar[Episode | None] = contextvars.ContextVar("theo_episode", default=None)


def current_episode() -> Episode | None:
    return _episode.get()


class use_episode:
    """``with use_episode(ep):`` makes every LLM call under it (even in worker threads) count against ``ep``."""

    def __init__(self, ep: Episode | None) -> None:
        self.ep, self._tok = ep, None

    def __enter__(self):
        self._tok = _episode.set(self.ep)
        return self.ep

    def __exit__(self, *exc):
        _episode.reset(self._tok)


class handoff:
    """Inside this block the episode check is skipped (rate pacing still applies): the closing reflection."""

    def __enter__(self):
        ep = _episode.get()
        self._ep, self._was = ep, (ep.handoff if ep else False)
        if ep:
            ep.handoff = True

    def __exit__(self, *exc):
        if self._ep:
            self._ep.handoff = self._was


def has_media(messages: list[dict]) -> bool:
    """True when any message carries an image / audio / video part. The model here is text only."""
    for m in messages or []:
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in MEDIA_PART_TYPES:
                    return True
    return False


@dataclass
class Ticket:
    id: int
    est: int
    slept: float = 0.0
    waited_for: str = ""


class LLMPacer:
    def __init__(self, rpm: int = 180, tpm: int = 11000, lat_hi: float = 4.0, lat_lo: float = 3.0, *,
                 db_path: str | None = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 rng: random.Random | None = None) -> None:
        self.rpm, self.base_tpm, self.lat_hi, self.lat_lo = rpm, tpm, lat_hi, lat_lo
        self._tpm_mult = 1.0
        self._clock, self._wall, self._sleep = clock, wall, sleep
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._events: list[dict] = []          # {id, t, w, tokens, final}
        self._ids = 0
        self._lat: deque[float] = deque(maxlen=LAT_WINDOW)
        self._backoff = False
        self._backoff_until = 0.0
        self._last_call = -1e9
        self._last_timeout_wall = 0.0
        self.mult = 1.0                         # estimate -> real tokens, learned from responses
        self.timeouts = 0
        self.backoffs = 0
        self.refusals = 0
        self.notify: Callable[[str], None] | None = None
        self._notified_at = -1e9
        self._enc = None
        self._tried_enc = False
        self.db_path = db_path
        self._db: sqlite3.Connection | None = None
        self._open_db()

    @property
    def tpm(self) -> int:
        return int(self.base_tpm * self._tpm_mult)

    @contextlib.contextmanager
    def boost(self, extra: float):
        """Briefly allow ``extra`` (0.10 = 10%) more tokens per minute, e.g. while she is mid-edit on a project."""
        with self._lock:
            self._tpm_mult = 1.0 + max(0.0, min(extra, 0.15))  # never close to the soft-throttle point
        try:
            yield
        finally:
            with self._lock:
                self._tpm_mult = 1.0

    # ------------------------------------------------------------------ persistence

    def _open_db(self) -> None:
        if not self.db_path:
            return
        try:
            self._db = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS pacer_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL)")
            self._load()
        except sqlite3.Error as exc:  # corrupt or unwritable: run on conservative in-memory defaults
            log.warning("pacer state unusable (%s); starting fresh", exc)
            self._db = None

    def _load(self) -> None:
        rows = dict(self._db.execute("SELECT key, value FROM pacer_state").fetchall())
        try:
            now_w, now_t = self._wall(), self._clock()
            for e in json.loads(rows.get("window_json", "[]")):
                age = now_w - float(e["w"])
                if 0 <= age < WINDOW_S:   # still inside the last minute: it still counts after a restart
                    self._events.append({"id": 0, "t": now_t - age, "w": float(e["w"]), "tokens": int(e["tokens"]), "final": True})
            self._lat.extend(float(x) for x in json.loads(rows.get("latency_window_json", "[]"))[-LAT_WINDOW:])
            if self._lat:
                self._last_call = now_t  # a restart is not a quiet spell: keep what the throttle detector has seen
            self._last_timeout_wall = float(rows.get("last_timeout_at", 0.0) or 0.0)
            self.mult = min(2.5, max(0.5, float(rows.get("mult", 1.0) or 1.0)))
            if now_w - self._last_timeout_wall < 20:  # restarted right after a timeout: stay gentle a moment
                self._backoff_until = now_t + 10
            self._db.execute("INSERT OR REPLACE INTO pacer_state VALUES ('boot_time', ?, ?)", (str(now_w), now_w))
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("pacer state unreadable (%s); starting fresh", exc)
            self._events.clear()
            self._lat.clear()

    def _save(self) -> None:
        if self._db is None:
            return
        now_w = self._wall()
        try:
            rows = {
                "window_json": json.dumps([{"w": e["w"], "tokens": e["tokens"]} for e in self._events if e["final"]]),
                "latency_window_json": json.dumps(list(self._lat)),
                "last_timeout_at": str(self._last_timeout_wall),
                "mult": str(self.mult),
            }
            with self._db:
                for k, v in rows.items():
                    self._db.execute("INSERT OR REPLACE INTO pacer_state VALUES (?, ?, ?)", (k, v, now_w))
        except sqlite3.Error as exc:
            log.warning("could not save pacer state: %s", exc)

    # ------------------------------------------------------------------ estimating

    def estimate(self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 256) -> int:
        """Tokens this call will probably use: prompt + half the allowed reply, scaled by what past calls taught us."""
        text = json.dumps(messages, ensure_ascii=False) + (json.dumps(tools, ensure_ascii=False) if tools else "")
        return max(1, int(self._count(text) * self.mult + max_tokens * 0.5))

    def _count(self, text: str) -> int:
        if not self._tried_enc:
            self._tried_enc = True
            try:
                import tiktoken
                self._enc = tiktoken.get_encoding("cl100k_base")
            except Exception:  # noqa: BLE001 - optional dependency, or no cached vocabulary offline
                self._enc = None
        if self._enc is not None:
            try:
                return len(self._enc.encode(text, disallowed_special=()))
            except Exception:  # noqa: BLE001
                pass
        return int(len(text) / 3.6)

    # ------------------------------------------------------------------ the gate

    def _trim(self, now: float) -> None:
        cut = now - WINDOW_S
        self._events = [e for e in self._events if e["t"] > cut]
        if now - self._last_call > IDLE_RESET_S and self._lat:
            self._lat.clear()
            self._backoff = False

    def _need(self, est: int, now: float) -> tuple[float, str]:
        """Seconds to wait before a call of ``est`` tokens may go, and why. No side effects beyond trimming."""
        self._trim(now)
        waits: list[tuple[float, str]] = []
        if self._backoff_until > now:
            waits.append((self._backoff_until - now, "timeout backoff"))
        if self._backoff and _episode.get() is not None:  # free time eases off; someone waiting on an answer never does
            waits.append((self._rng.uniform(2.0, 5.0), "soft throttle"))
        used = sum(e["tokens"] for e in self._events)
        if used + est > self.tpm and self._events:
            over, cum = used + est - self.tpm, 0
            for e in sorted(self._events, key=lambda x: x["t"]):  # wait until enough old tokens have aged out
                cum += e["tokens"]
                if cum >= over:
                    waits.append((e["t"] + WINDOW_S - now, "token budget"))
                    break
            else:
                waits.append((WINDOW_S, "token budget"))
        if sum(1 for e in self._events if e.get("rpm", True)) >= self.rpm:
            oldest = min(e["t"] for e in self._events if e.get("rpm", True))
            waits.append((oldest + WINDOW_S - now, "request budget"))
        if not waits:
            return 0.0, ""
        w, why = max(waits, key=lambda x: x[0])
        return max(0.0, w), why

    def wait_needed(self, est: int) -> tuple[float, str]:
        with self._lock:
            w, why = self._need(est, self._clock())
        return (w, why) if w > 0 else (0.0, "")

    def acquire(self, est: int, max_wait: float | None = None) -> Ticket:
        """Block until a call of ``est`` tokens may go (jittered), reserving its tokens. Raises ``EpisodeBudget`` /
        ``PacerWouldBlock`` instead of waiting when the caller's budget says waiting is not worth it."""
        ep = _episode.get()
        slept, reason = 0.0, ""
        soft_done = False
        if ep is not None:
            stop = ep.stop_reason(est)
            if stop:
                ep.ended_for = stop
                raise EpisodeBudget(stop)
        while True:
            with self._lock:
                now = self._clock()
                wait, why = self._need(est, now)
                if wait > 0 and why == "soft throttle" and soft_done:
                    wait = 0.0  # one jittered pause per call is the backoff; do not loop on it
                if wait <= 0:
                    self._ids += 1
                    self._events.append({"id": self._ids, "t": now, "w": self._wall(), "tokens": est, "final": False})
                    self._last_call = now
                    return Ticket(self._ids, est, slept, reason)
            jittered = wait + self._rng.uniform(0, wait * 0.3)
            if ep is not None:
                stop = ep.stop_reason(est, jittered)
                if stop:
                    ep.ended_for = stop
                    raise EpisodeBudget(stop)
            if max_wait is not None and slept + jittered > max_wait:
                raise PacerWouldBlock(slept + jittered, why)
            if why == "soft throttle":
                soft_done = True
            reason = why
            if jittered > 2.0 or why == "soft throttle":
                self._say(f"Thinking… (rate-limited: {why})")
            log.info("pacer: waiting %.1fs (%s)", jittered, why)
            self._sleep(jittered)
            slept += jittered
            if ep is not None:
                ep.slept += jittered

    # ------------------------------------------------------------------ reporting back

    def done(self, ticket: Ticket, usage: dict | None, latency: float) -> None:
        """A call finished. Replace the estimate with the real token count and feed the latency detector."""
        real = None
        if isinstance(usage, dict):
            real = usage.get("total_tokens") or ((usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)) or None
        with self._lock:
            tokens = int(real) if real else ticket.est
            for e in self._events:
                if e["id"] == ticket.id:
                    e["tokens"], e["final"] = tokens, True
            if real and ticket.est > 0:
                ratio = tokens / ticket.est   # drift: nudge the multiplier toward what the API actually charges
                self.mult = min(2.5, max(0.5, self.mult * (0.9 + 0.1 * ratio)))
            self._lat.append(float(latency))
            self._judge()
            self._save()
        ep = _episode.get()
        if ep is not None:
            ep.spent += tokens

    def failed(self, ticket: Ticket, *, timeout: bool = False) -> None:
        """A call failed. A timeout (or 429) counts as a throttle signal: keep its tokens spent and back off."""
        with self._lock:
            for e in self._events:
                if e["id"] == ticket.id:
                    e["final"] = True
            if timeout:
                self.timeouts += 1
                self._last_timeout_wall = self._wall()
                self._backoff = True
                self._backoff_until = self._clock() + self._rng.uniform(5.0, 10.0)
                self.backoffs += 1
                log.warning("pacer: timeout/429 treated as throttling; backing off")
            self._save()
        ep = _episode.get()
        if ep is not None:
            ep.spent += ticket.est
        if timeout:
            self._say("Thinking… (rate-limited)")

    def _judge(self) -> None:
        recent = list(self._lat)[-LAT_JUDGE:]
        if len(recent) < LAT_JUDGE - 1:
            return
        med = statistics.median(recent)
        if not self._backoff and med > self.lat_hi:
            self._backoff = True
            self.backoffs += 1
            log.warning("pacer: median latency %.1fs > %.1fs, easing off", med, self.lat_hi)
        elif self._backoff and med < self.lat_lo:
            self._backoff = False
            log.info("pacer: latency back to %.1fs, normal pace", med)

    def try_charge(self, est: int) -> tuple[bool, float, str]:
        """Spend ``est`` tokens of the budget on something that is not an API call (a program whose output she will read
        back). Never waits: returns (False, seconds_until_it_fits, why) when the budget can't take it right now."""
        ep = _episode.get()
        with self._lock:
            now = self._clock()
            wait, why = self._need(est, now)
            if wait > 0:
                return False, wait, why
            if ep is not None:
                stop = ep.stop_reason(est)
                if stop:
                    return False, 0.0, "episode " + stop
            self._events.append({"id": 0, "t": now, "w": self._wall(), "tokens": est, "final": True, "rpm": False})
            self._save()
        if ep is not None:
            ep.spent += est
        return True, 0.0, ""

    def refused(self) -> None:
        self.refusals += 1

    def _say(self, text: str) -> None:
        now = self._clock()
        if self.notify and now - self._notified_at > 10:
            self._notified_at = now
            try:
                self.notify(text)
            except Exception:  # noqa: BLE001 - telemetry must never break a call
                pass

    # ------------------------------------------------------------------ telemetry

    def snapshot(self) -> dict:
        with self._lock:
            now = self._clock()
            self._trim(now)
            lat = list(self._lat)
            return {
                "rpm_used": sum(1 for e in self._events if e.get("rpm", True)), "rpm_limit": self.rpm,
                "tpm_used": sum(e["tokens"] for e in self._events), "tpm_limit": self.tpm, "boosted": self._tpm_mult > 1.0,
                "pending": any(not e["final"] for e in self._events),
                "latency_avg": round(sum(lat) / len(lat), 2) if lat else 0.0,
                "latency_median": round(statistics.median(lat[-LAT_JUDGE:]), 2) if lat else 0.0,
                "backoff": self._backoff or self._backoff_until > now,
                "timeouts": self.timeouts, "backoffs": self.backoffs, "refusals": self.refusals,
                "multiplier": round(self.mult, 3),
            }

    def episode(self, budget: int = 9000, wall_s: float = 45.0, sleep_cap_s: float = 30.0) -> Episode:
        return Episode(budget=budget, wall_s=wall_s, sleep_cap_s=sleep_cap_s, clock=self._clock, started=self._clock())
