"""Pool of Gemini API keys: hand out working keys, park exhausted ones until their quota resets.

State is persisted (hashed key ids only, never the keys) so a restart the same day doesn't
reuse a key that already hit its free daily limit.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("keys")

_DAILY_MARKERS = ("per day", "perday", "per_day", "daily", "rpd", "requests per day", "generaterequestsperday")


def key_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def label(key: str) -> str:
    return f"…{key[-4:]}" if len(key) >= 4 else "…"


def next_daily_reset(now: float | None = None) -> float:
    """Gemini free-tier daily quotas reset at midnight US Pacific time."""
    now = now or time.time()
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles")
    except Exception:
        tz = timezone(timedelta(hours=-8))
    local = datetime.fromtimestamp(now, tz)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp() + 60   # small safety margin


def is_daily_limit(error_text: str) -> bool:
    text = (error_text or "").lower()
    return any(m in text for m in _DAILY_MARKERS)


@dataclass
class KeyState:
    key: str
    exhausted_until: float = 0.0
    reason: str = ""
    sessions: int = 0
    rate_limits: int = 0
    last_used: float = 0.0
    id: str = field(init=False)

    def __post_init__(self) -> None:
        self.id = key_id(self.key)

    def available(self, now: float) -> bool:
        return now >= self.exhausted_until


class KeyPool:
    def __init__(self, keys: list[str], state_path: str | Path | None = None, cooldown_s: float = 900):
        seen: set[str] = set()
        self.keys = [KeyState(k) for k in keys if k and not (k in seen or seen.add(k))]
        self.state_path = Path(state_path) if state_path else None
        self.cooldown_s = cooldown_s
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return
        now = time.time()
        for k in self.keys:
            st = data.get(k.id)
            if st and st.get("exhausted_until", 0) > now:
                k.exhausted_until, k.reason = st["exhausted_until"], st.get("reason", "")

    def _save(self) -> None:
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        data = {k.id: {"exhausted_until": k.exhausted_until, "reason": k.reason} for k in self.keys
                if k.exhausted_until > time.time()}
        self.state_path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    # ------------------------------------------------------------ API
    def __len__(self) -> int:
        return len(self.keys)

    def available(self, now: float | None = None) -> list[KeyState]:
        now = now or time.time()
        return sorted((k for k in self.keys if k.available(now)), key=lambda k: k.last_used)

    def take(self, n: int = 2, exclude: tuple[str, ...] = ()) -> list[str] | None:
        """n keys for one session, least recently used first. Distinct when possible; reuses one
        key for both agents if only one is left (free tier allows several concurrent sessions)."""
        avail = [k for k in self.available() if k.key not in exclude] or self.available()
        if not avail:
            return None
        picked = [avail[i % len(avail)] for i in range(n)]
        now = time.time()
        for k in picked:
            k.last_used = now
        return [k.key for k in picked]

    def mark_session(self, keys: list[str]) -> None:
        for k in self.keys:
            if k.key in keys:
                k.sessions += 1

    def mark_exhausted(self, key: str, error_text: str = "") -> float:
        """Park a key. Daily-quota errors wait for the Pacific-midnight reset, others a cooldown."""
        for k in self.keys:
            if k.key == key:
                k.rate_limits += 1
                daily = is_daily_limit(error_text)
                k.exhausted_until = next_daily_reset() if daily else time.time() + self.cooldown_s
                k.reason = "daily quota" if daily else "rate limited"
                log.warning("API key %s %s -> parked until %s", label(key), k.reason,
                            datetime.fromtimestamp(k.exhausted_until).strftime("%Y-%m-%d %H:%M"))
                self._save()
                return k.exhausted_until
        return 0.0

    def summary(self) -> list[dict]:
        now = time.time()
        out = []
        for k in self.keys:
            if k.available(now):
                status = "available"
            else:
                status = f"{k.reason} · back {datetime.fromtimestamp(k.exhausted_until).strftime('%d %b %H:%M')}"
            out.append({"label": label(k.key), "status": status, "sessions": k.sessions})
        return out
