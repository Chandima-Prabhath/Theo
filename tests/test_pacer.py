import json
import random
import threading
from types import SimpleNamespace as NS

import pytest
import requests

from theo.config import Config
from theo.llm import client as client_mod
from theo.llm.client import NIMClient, NIMResponse
from theo.llm.pacer import (Episode, EpisodeBudget, LLMPacer, PacerWouldBlock, handoff, has_media, use_episode)


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def make(clk=None, **kw):
    clk = clk or Clock()
    p = LLMPacer(clock=clk.now, wall=clk.now, sleep=clk.sleep, rng=random.Random(1), **kw)
    return p, clk


def call(p, clk, est=500, latency=1.0, tokens=None):
    t = p.acquire(est)
    clk.t += latency
    p.done(t, {"total_tokens": tokens if tokens is not None else est}, latency)
    return t


def test_token_budget_waits_for_the_window_to_roll():
    p, clk = make(rpm=180, tpm=11000)
    for _ in range(10):
        call(p, clk, est=1000, latency=0.1)
    assert p.snapshot()["tpm_used"] == 10000
    t = p.acquire(2000)  # 12k would be over: must wait until the oldest calls age out
    assert t.slept > 0 and p.snapshot()["tpm_used"] <= 11000
    assert clk.slept and 55 < clk.slept[0] < 80


def test_request_budget():
    p, clk = make(rpm=5, tpm=10**9)
    for _ in range(5):
        call(p, clk, est=1, latency=0.01)
    t = p.acquire(1)
    assert t.waited_for == "request budget" and t.slept > 50


def test_real_usage_replaces_the_estimate():
    p, clk = make()
    t = p.acquire(900)
    assert p.snapshot()["pending"]
    p.done(t, {"total_tokens": 300}, 1.0)
    snap = p.snapshot()
    assert snap["tpm_used"] == 300 and not snap["pending"]


def test_soft_throttle_backs_off_then_recovers():
    p, clk = make()
    for lat in [2, 2, 3, 4, 5, 6, 7]:
        call(p, clk, latency=lat)
    assert p.snapshot()["backoff"], "median latency above 4s must trigger a backoff"
    before = len(clk.slept)
    t = p.acquire(10)  # someone is waiting on an answer: never slowed by the soft throttle
    assert t.slept == 0
    p.done(t, {"total_tokens": 10}, 0.1)
    with use_episode(Episode(budget=9000, wall_s=45)):  # her free time is
        before = len(clk.slept)
        t = p.acquire(10)
        assert any(2.0 <= s <= 6.5 for s in clk.slept[before:]) and t.waited_for == "soft throttle"
        p.done(t, {"total_tokens": 10}, 0.1)

    p2, clk2 = make()
    for lat in [7, 6, 5, 4, 3, 2, 2]:
        call(p2, clk2, latency=lat)
    assert not p2.snapshot()["backoff"], "back under 3s clears it"


def test_backoff_clears_after_a_quiet_spell():
    p, clk = make()
    for lat in [7, 7, 7, 7]:
        call(p, clk, latency=lat)
    assert p.snapshot()["backoff"]
    clk.t += 40  # nothing was sent for a while: the throttle has cooled
    t = p.acquire(10)
    assert t.slept == 0


def test_timeout_is_a_throttle_signal_and_never_retried_at_once():
    p, clk = make()
    t = p.acquire(800)
    p.failed(t, timeout=True)
    snap = p.snapshot()
    assert snap["timeouts"] == 1 and snap["backoff"] and snap["tpm_used"] == 800  # the failed call still counts
    t2 = p.acquire(100)
    assert t2.slept >= 5.0  # waited before the next send


def test_concurrent_acquires_never_overspend():
    p = LLMPacer(rpm=1000, tpm=3000, sleep=lambda s: None)
    # real clock, no sleeping: use max_wait to refuse instead of waiting
    got, refused = [], []

    def go():
        try:
            got.append(p.acquire(400, max_wait=0))
        except PacerWouldBlock:
            refused.append(1)

    threads = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 7 and len(refused) == 3  # 7 * 400 <= 3000 < 8 * 400


def test_state_survives_a_restart(tmp_path):
    db = str(tmp_path / "p.db")
    clk = Clock()
    p, _ = make(clk, db_path=db)
    call(p, clk, est=4000, latency=2.0)
    clk.t += 5
    q, _ = make(clk, db_path=db)
    assert q.snapshot()["tpm_used"] == 4000 and q.snapshot()["latency_avg"] == 2.0
    clk.t += 61
    r, _ = make(clk, db_path=db)
    assert r.snapshot()["tpm_used"] == 0  # a minute later it no longer counts


def test_corrupt_state_falls_back_to_defaults(tmp_path):
    db = tmp_path / "bad.db"
    db.write_bytes(b"not a sqlite file at all" * 50)
    p = LLMPacer(db_path=str(db))
    assert p.snapshot()["tpm_used"] == 0
    p.done(p.acquire(5), {"total_tokens": 5}, 0.1)


def test_estimate_learns_from_real_usage():
    p, clk = make()
    msgs = [{"role": "user", "content": "x" * 3600}]
    base = p.estimate(msgs, max_tokens=0)
    for _ in range(30):
        call(p, clk, est=base, tokens=base * 2, latency=0.1)
        clk.t += 61
    assert p.estimate(msgs, max_tokens=0) > base * 1.5


# ------------------------------------------------------------------ episodes

def test_episode_ends_cleanly_when_the_token_budget_is_spent():
    p, clk = make()
    ep = p.episode(budget=1500, wall_s=45)
    with use_episode(ep):
        call(p, clk, est=900, tokens=900)
        with pytest.raises(EpisodeBudget) as e:
            p.acquire(900)
        assert e.value.reason == "token budget" and ep.ended_for == "token budget"
        with handoff():  # the closing note is always allowed
            p.acquire(900)


def test_episode_gives_up_when_waiting_would_blow_the_clock():
    p, clk = make(rpm=180, tpm=2000)
    ep = p.episode(budget=9000, wall_s=45, sleep_cap_s=30)
    with use_episode(ep):
        call(p, clk, est=1900, tokens=1900, latency=0.1)
        with pytest.raises(EpisodeBudget) as e:
            p.acquire(1500)  # would have to wait ~60s
        assert e.value.reason in ("time", "rate budget")


# ------------------------------------------------------------------ client

def cfg(**over):
    c = Config.load()
    for k, v in over.items():
        setattr(c, k, v)
    return c


def test_media_is_refused_without_touching_the_api_or_the_budget():
    assert has_media([{"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "x"}}]}])
    assert not has_media([{"role": "user", "content": "just text"}, {"role": "user", "content": [{"type": "text", "text": "ok"}]}])
    c = NIMClient(cfg(nvidia_api_key="k"))
    c.pacer = LLMPacer()
    c._session = NS(post=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call the API")), headers={})
    r = c.chat([{"role": "user", "content": [{"type": "input_audio", "input_audio": {}}]}])
    assert r.finish_reason == "refused" and "text" in r.content
    snap = c.pacer.snapshot()
    assert snap["refusals"] == 1 and snap["rpm_used"] == 0


def test_client_reports_real_usage_and_treats_timeouts_as_throttling():
    c = NIMClient(cfg(nvidia_api_key="k"))
    c.pacer = LLMPacer(sleep=lambda s: None)
    body = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}], "usage": {"total_tokens": 321}}
    c._session = NS(post=lambda *a, **k: NS(status_code=200, json=lambda: body), headers={})
    out = c.chat([{"role": "user", "content": "hello"}], stream=False)
    assert out.text == "hi" and c.pacer.snapshot()["tpm_used"] == 321

    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise requests.ReadTimeout("slow")

    c._session = NS(post=boom, headers={})
    with pytest.raises(client_mod.NIMError):
        c.chat([{"role": "user", "content": "hello"}], stream=False, attempts=3)
    assert len(calls) == 1, "a timeout is never retried straight away"
    assert c.pacer.snapshot()["timeouts"] == 1 and c.pacer.snapshot()["backoff"]


def test_probe_curve_replay_backs_off_before_the_timeout():
    """The measured curve: latency 1-3s for 7 calls, then climbing 3 -> 8s. We must be easing off by call 8-10."""
    p, clk = make()
    curve = [1, 1.2, 1.5, 2, 2.4, 2.8, 3, 4.5, 6, 8, 8]
    eased_at = None
    for i, lat in enumerate(curve, 1):
        call(p, clk, est=700, latency=lat, tokens=754)
        if p.snapshot()["backoff"] and eased_at is None:
            eased_at = i
    assert eased_at is not None and eased_at <= 10
