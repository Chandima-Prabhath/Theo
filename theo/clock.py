"""Current time in the timezone Theo should speak in (``THEO_TIMEZONE``)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def now(tz_name: str = "") -> datetime:
    """Aware ``datetime`` in ``tz_name`` (falls back to the host's local zone)."""
    if tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001 - bad name: use the host zone instead
            pass
    return datetime.now().astimezone()


def describe(tz_name: str = "") -> str:
    """'Saturday, 2026-12-19, 1:40 PM (Asia/Colombo)' for prompts and the time tool."""
    t = now(tz_name)
    clock = t.strftime("%I:%M %p").lstrip("0")
    return f"{t:%A, %Y-%m-%d}, {clock} ({tz_name or t.tzname()})"
