"""Provider chain: try the preferred LLM, fall back to the next one when it fails.

    FailoverLLM
      1. nim     (NVIDIA hosted, fast, free tier that may disappear)
      2. ollama  (self-hosted small model on this machine's CPU)

The order comes from ``cfg.llm_order`` and is read on every call, so ``/llm
primary`` takes effect immediately. A provider that fails is skipped for
``llm_cooldown_s`` seconds (so a dead one does not add its timeout to every
turn) and then tried again.
"""
from __future__ import annotations

import logging
import threading
import time

from theo.config import Config
from theo.llm.client import NIMClient, NIMError, NIMResponse, OllamaClient
from theo.llm.pacer import EpisodeBudget, LLMPacer, PacerWouldBlock

log = logging.getLogger("theo.llm.failover")


class FailoverLLM:
    """Same ``chat()`` signature as one client, but with automatic fallback."""

    def __init__(self, cfg: Config, providers: dict[str, NIMClient] | None = None) -> None:
        self.cfg = cfg
        self.providers: dict[str, NIMClient] = providers or {
            "nim": NIMClient(cfg),
            "ollama": OllamaClient(cfg),
        }
        self.pacer: LLMPacer | None = None
        if providers is None and getattr(cfg, "pacer_enabled", False):
            self.pacer = LLMPacer(cfg.pacer_rpm, cfg.pacer_tpm, cfg.pacer_latency_hi_s, cfg.pacer_latency_lo_s,
                                  db_path=cfg.pacer_db_path or None)
            self.providers["nim"].pacer = self.pacer  # only the hosted API is rate limited
        self._down_until: dict[str, float] = {}
        self._last_error: dict[str, str] = {}
        self._lock = threading.Lock()
        self.active: str | None = None  # provider that answered last

    # ------------------------------------------------------------------ API

    def order(self) -> list[str]:
        return [n for n in self.cfg.providers if n in self.providers]

    def chat(self, messages, tools=None, **kw) -> NIMResponse:
        names = self.order()
        if not names:
            raise NIMError("no LLM provider is configured (see LLM_PROVIDERS)")
        now = time.monotonic()
        with self._lock:
            ready = [n for n in names if self._down_until.get(n, 0.0) <= now]
        # providers cooling down are still tried, but only after the healthy ones
        sequence = ready + [n for n in names if n not in ready]
        errors: list[str] = []
        for i, name in enumerate(sequence):
            client = self.providers[name]
            has_next = i + 1 < len(sequence)
            call_kw = dict(kw)
            if has_next and name != names[0]:
                # fail over quickly past a middle provider; but the preferred one gets its normal retry,
                # because a one-off 502 from it is far better than answering with a tiny local model
                call_kw.setdefault("attempts", 1)
            try:
                response = client.chat(messages, tools, **call_kw)
            except (EpisodeBudget, PacerWouldBlock):
                raise  # the episode is over, not the provider: do not spill the work onto the fallback model
            except Exception as exc:  # noqa: BLE001 - any failure means "try the next one"
                self._mark_down(name, str(exc))
                errors.append(f"{name}: {exc}")
                if has_next:
                    log.warning("LLM provider %s failed (%s); trying %s", name, exc, sequence[i + 1])
                continue
            with self._lock:
                self._down_until.pop(name, None)
                self._last_error.pop(name, None)
            if name != names[0]:
                log.warning("answered by fallback provider %s (%s is the preferred one)", name, names[0])
            if self.active != name:
                log.info("LLM provider in use: %s (model %s)", name, client.model)
            self.active = name
            self.last_model = client.model
            return response
        raise NIMError("all LLM providers failed: " + " | ".join(errors))

    # --------------------------------------------------------------- health

    def _mark_down(self, name: str, error: str) -> None:
        with self._lock:
            self._down_until[name] = time.monotonic() + self.cfg.llm_cooldown_s
            self._last_error[name] = error[:200]

    def mark_ok(self, name: str) -> None:
        with self._lock:
            self._down_until.pop(name, None)
            self._last_error.pop(name, None)

    def status_lines(self) -> list[str]:
        now = time.monotonic()
        lines = []
        with self._lock:
            for i, name in enumerate(self.order()):
                client = self.providers[name]
                down = self._down_until.get(name, 0.0) - now
                state = f"cooling down {down:.0f}s ({self._last_error.get(name, '?')})" if down > 0 else "ok"
                role = "primary" if i == 0 else "fallback"
                mark = " ← last answer" if self.active == name else ""
                lines.append(f"{role} `{name}` · `{client.model}` · {state}{mark}")
        return lines

    # NIM-compatible attribute kept so older call sites keep working
    @property
    def model(self) -> str:
        names = self.order()
        return self.providers[names[0]].model if names else ""
