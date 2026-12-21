"""Who may open the HUD, and as whom.

The old design was one shared token in the link: whoever held the link was "the owner".
Now the link carries a **passport**: a single-use, short-lived secret minted by the bot for
ONE Discord user in ONE server, at that user's current access level.

    /hud link  ->  bot.mint(principal)  ->  https://host/login?p=<passport>
    browser opens it -> an interstitial page (so link-preview bots can't spend it)
    -> the user presses "Enter" -> POST /login -> passport is burned,
       a session cookie (HttpOnly, SameSite=Strict) is issued -> redirect to /

After that the page, the websocket and every command it sends belong to a session that
knows the Discord user, so the bot treats typed lines as coming from that person with
that person's real access level. Nothing in the URL works a second time, strangers with
a copied link (after it was used or expired) get nothing, and ``revoke`` kills sessions.
Only SHA-256 hashes of passports and session ids are kept in memory.
"""
from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass, field

PASSPORT_TTL_S = 120.0
SESSION_IDLE_S = 12 * 3600.0
SESSION_MAX_S = 7 * 24 * 3600.0
MAX_PASSPORTS = 200


def _h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    """A real Discord user as the HUD knows them."""
    user_id: int
    name: str
    level: int  # theo.access.Level value at the time the passport was minted
    level_label: str
    guild_id: int | None = None
    is_admin: bool = False  # may open the debug console and control the bot


@dataclass
class Session:
    principal: Principal
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    sid_hash: str = ""


class HudAuth:
    def __init__(self, *, ttl: float = PASSPORT_TTL_S, idle: float = SESSION_IDLE_S, max_age: float = SESSION_MAX_S,
                 legacy_token: str = "") -> None:
        self.ttl, self.idle, self.max_age = ttl, idle, max_age
        self.legacy_token = legacy_token  # break-glass for headless viewers; empty = disabled
        self._passports: dict[str, tuple[Principal, float]] = {}
        self._sessions: dict[str, Session] = {}
        self._attempts: dict[str, list[float]] = {}

    # --------------------------------------------------------------- passports

    def mint(self, principal: Principal) -> str:
        now = time.time()
        self._passports = {k: v for k, v in self._passports.items() if v[1] > now}
        # one live passport per user: asking for a new link cancels the old one
        self._passports = {k: v for k, v in self._passports.items() if v[0].user_id != principal.user_id}
        if len(self._passports) >= MAX_PASSPORTS:
            self._passports.pop(next(iter(self._passports)))
        secret = secrets.token_urlsafe(32)
        self._passports[_h(secret)] = (principal, now + self.ttl)
        return secret

    def peek(self, secret: str) -> Principal | None:
        """Look at a passport without spending it (for the interstitial page)."""
        entry = self._passports.get(_h(secret or ""))
        if entry and entry[1] > time.time():
            return entry[0]
        return None

    def redeem(self, secret: str) -> tuple[str, Principal] | None:
        """Spend a passport. Returns (session id, principal) once, and never again."""
        entry = self._passports.pop(_h(secret or ""), None)
        if not entry or entry[1] <= time.time():
            return None
        principal = entry[0]
        sid = secrets.token_urlsafe(32)
        self._sessions[_h(sid)] = Session(principal, sid_hash=_h(sid))
        return sid, principal

    # ---------------------------------------------------------------- sessions

    def session(self, sid: str | None, *, touch: bool = True) -> Session | None:
        if not sid:
            return None
        key = _h(sid)
        s = self._sessions.get(key)
        if s is None:
            return None
        now = time.time()
        if now - s.last_seen > self.idle or now - s.created > self.max_age:
            self._sessions.pop(key, None)
            return None
        if touch:
            s.last_seen = now
        return s

    def legacy_session(self, given: str) -> Session | None:
        """Optional shared-token access (OBS/headless). Treated as a view-only guest, never an admin."""
        import hmac
        if self.legacy_token and given and hmac.compare_digest(given.encode(), self.legacy_token.encode()):
            return Session(Principal(0, "viewer", 1, "viewer", None, False))
        return None

    def end(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(_h(sid), None)

    def revoke(self, user_id: int | None = None) -> int:
        """Kill every session (or one user's) and any unspent passports."""
        keys = [k for k, s in self._sessions.items() if user_id is None or s.principal.user_id == user_id]
        for k in keys:
            self._sessions.pop(k, None)
        for k in [k for k, v in self._passports.items() if user_id is None or v[0].user_id == user_id]:
            self._passports.pop(k, None)
        return len(keys)

    def live_sessions(self) -> list[dict]:
        now = time.time()
        return [{"user": s.principal.name, "level": s.principal.level_label, "age_s": int(now - s.created),
                 "idle_s": int(now - s.last_seen)} for s in self._sessions.values()]

    # ------------------------------------------------------------- rate limit

    def too_many_attempts(self, ip: str, limit: int = 8, window: float = 60.0) -> bool:
        now = time.time()
        hits = [t for t in self._attempts.get(ip, []) if now - t < window]
        hits.append(now)
        self._attempts[ip] = hits
        if len(self._attempts) > 500:
            self._attempts = {k: v for k, v in self._attempts.items() if v and now - v[-1] < window}
        return len(hits) > limit
