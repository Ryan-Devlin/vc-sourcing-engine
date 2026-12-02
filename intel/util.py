"""Small shared helpers: time, ids, JSON, hashing."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

# Timestamps are stored in UTC. Every calendar boundary (a day's quota, a
# month's budget, a weekly release) and every date shown to people is Eastern.
EASTERN = ZoneInfo("America/New_York")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def eastern_today(now: datetime | None = None) -> str:
    """Today's Eastern calendar date, e.g. for once-a-day job keys."""
    return (now or datetime.now(timezone.utc)).astimezone(EASTERN).date().isoformat()


def eastern_midnight(day: date) -> str:
    """The UTC instant an Eastern calendar day starts, comparable with stored timestamps."""
    return (datetime.combine(day, time.min, EASTERN).astimezone(timezone.utc)
            .isoformat(timespec="microseconds").replace("+00:00", "Z"))


def eastern_day_start(now: datetime | None = None) -> str:
    return eastern_midnight(date.fromisoformat(eastern_today(now)))


def eastern_month_start(now: datetime | None = None) -> str:
    return eastern_midnight(date.fromisoformat(eastern_today(now)).replace(day=1))


def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex
    return f"{prefix}_{value}" if prefix else value


def stable_id(prefix: str, *parts: object) -> str:
    """Deterministic id for idempotent writes (same inputs, same id)."""
    digest = hashlib.sha256(
        "\x1f".join(str(part) for part in parts).encode("utf-8")
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)


def loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def content_hash(value: Any) -> str:
    text = value if isinstance(value, str) else dumps(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_time(value: Any) -> datetime | None:
    """Parse ISO timestamps and plain dates; return aware UTC or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    for candidate in (text, text[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    # Partial dates from profiles: "2021-03" or "2021".
    for fmt, length in (("%Y-%m", 7), ("%Y", 4)):
        try:
            parsed = datetime.strptime(text[:length], fmt)
            return parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def age_days(event_at: Any, now: datetime | None = None) -> float | None:
    moment = parse_time(event_at)
    if moment is None:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0.0, (now - moment).total_seconds() / 86400.0)


def freshness(age: float | None, half_life_days: float | None) -> float:
    """Exponential decay: 0.5 ** (age / half_life). Static signals return 1."""
    if half_life_days is None or half_life_days <= 0:
        return 1.0
    if age is None:
        # An event of unknown date cannot claim to be fresh.
        return 0.0
    return math.pow(0.5, age / float(half_life_days))


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}
