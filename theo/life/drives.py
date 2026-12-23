"""Simple needs that shape what Theo feels like doing: energy, curiosity, social.

Not a claim about consciousness: a small, inspectable model, so her free time has
a reason behind it and the research record shows why she picked what she did.
"""
from __future__ import annotations

import random
import time

URGES = ("explore", "reflect", "build", "continue", "reach_out", "rest")


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


class Drives:
    def __init__(self, energy: float = 0.8, curiosity: float = 0.6, social: float = 0.4) -> None:
        self.energy, self.curiosity, self.social = energy, curiosity, social
        self._t = time.monotonic()

    def tick(self, seconds: float, alone: bool) -> None:
        """Time passes: curiosity builds, energy slowly returns, loneliness grows while nobody is around."""
        h = seconds / 3600.0
        self.curiosity = _clamp(self.curiosity + 0.25 * h)
        self.energy = _clamp(self.energy + 0.3 * h)
        self.social = _clamp(self.social + (0.3 if alone else -0.2) * h)

    def after(self, urge: str, ok: bool = True) -> None:
        if urge == "explore":
            self.curiosity = _clamp(self.curiosity - 0.35)
            self.energy = _clamp(self.energy - 0.12)
        elif urge == "build":
            self.curiosity = _clamp(self.curiosity - 0.15)
            self.energy = _clamp(self.energy - 0.18)
        elif urge == "continue":
            self.curiosity = _clamp(self.curiosity - 0.1)
            self.energy = _clamp(self.energy - 0.15)
        elif urge == "reflect":
            self.energy = _clamp(self.energy - 0.05)
        elif urge == "reach_out":
            self.social = _clamp(self.social - 0.4)
        elif urge == "rest":
            self.energy = _clamp(self.energy + 0.25)
        if not ok:
            self.energy = _clamp(self.energy - 0.05)

    def talked(self) -> None:
        self.social = _clamp(self.social - 0.3)

    def weights(self, has_audience: bool, may_speak: bool, project: bool = False) -> dict[str, float]:
        w = {
            "explore": 0.2 + self.curiosity * self.energy * 1.6,
            "build": 0.1 + self.curiosity * self.energy * 0.8,
            "reflect": 0.25 + (1 - self.energy) * 0.3,
            "rest": 0.05 + max(0.0, 0.5 - self.energy) * 2.0,
            "reach_out": (0.05 + self.social * 1.2) if (has_audience and may_speak) else 0.0,
            # an unfinished project pulls: it is what makes a build last more than one sitting
            "continue": (0.3 + self.energy * 0.9) if project else 0.0,
        }
        if self.energy < 0.2:
            w["explore"] = w["build"] = w["continue"] = 0.02
        return w

    def choose(self, has_audience: bool, may_speak: bool, rng: random.Random | None = None, project: bool = False) -> str:
        w = self.weights(has_audience, may_speak, project)
        r = rng or random
        return r.choices(list(w), weights=list(w.values()))[0]

    def mood(self) -> str:
        if self.energy < 0.25:
            return "tired"
        if self.social > 0.8:
            return "a bit lonely"
        if self.curiosity > 0.75:
            return "restless and curious"
        if self.energy > 0.7 and self.curiosity < 0.4:
            return "content"
        return "calm"

    def vitals(self) -> dict:
        return {"energy": round(self.energy, 2), "curiosity": round(self.curiosity, 2), "social": round(self.social, 2)}

    def dump(self) -> str:
        return f"{self.energy:.3f},{self.curiosity:.3f},{self.social:.3f}"

    @classmethod
    def load(cls, s: str) -> "Drives":
        try:
            e, c, so = (float(x) for x in s.split(","))
            return cls(e, c, so)
        except Exception:  # noqa: BLE001
            return cls()
