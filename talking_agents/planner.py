"""Session planning: random session length in [min, max], random idle gap in [gap_min, gap_max],
as many sessions as fit in the total duration (and/or an optional max session count).

Pure logic, unit-tested. All times in seconds.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass


def parse_duration(value) -> float:
    """'90' -> 90 s, '45s', '20m', '2h', '1h30m', '1.5h' -> seconds. Numbers pass through."""
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower().replace(" ", "")
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"bad duration {value!r} (use e.g. 90, 45s, 20m, 2h, 1h30m)")
    return sum(float(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in parts)


@dataclass
class Plan:
    min_session_s: float
    max_session_s: float
    total_duration_s: float = 0.0     # 0 = no time budget (run until max_sessions or Stop)
    max_sessions: int = 0             # 0 = no cap
    gap_min_s: float = 0.0
    gap_max_s: float = 0.0
    overhead_s: float = 60.0          # per-session time outside the conversation (connect, record, upload)

    @classmethod
    def from_config(cls, s: dict) -> "Plan":
        lo = parse_duration(s.get("min_session_s", s.get("min_duration_s", 600)))
        hi = parse_duration(s.get("max_session_s", lo)) or lo
        gap_lo = parse_duration(s.get("gap_min_s", s.get("gap_between_sessions_s", 0)))
        gap_hi = parse_duration(s.get("gap_max_s", gap_lo))
        return cls(min_session_s=lo, max_session_s=max(lo, hi),
                   total_duration_s=parse_duration(s.get("total_duration_s", 0)),
                   max_sessions=int(s.get("max_sessions", s.get("target_sessions", 0)) or 0),
                   gap_min_s=gap_lo, gap_max_s=max(gap_lo, gap_hi),
                   overhead_s=parse_duration(s.get("overhead_estimate_s", 60)))

    def validate(self) -> None:
        if self.min_session_s <= 0:
            raise ValueError("minimum session duration must be > 0")
        if self.total_duration_s and self.total_duration_s < self.min_session_s:
            raise ValueError("total duration is shorter than one minimum session")

    def remaining(self, elapsed_s: float) -> float:
        return float("inf") if not self.total_duration_s else self.total_duration_s - elapsed_s

    def next_session_length(self, elapsed_s: float, completed: int, rng: random.Random | None = None) -> float | None:
        """Conversation length for the next session, or None when the run is complete."""
        rng = rng or random
        if self.max_sessions and completed >= self.max_sessions:
            return None
        room = self.remaining(elapsed_s) - self.overhead_s
        if room < self.min_session_s:
            return None
        return rng.uniform(self.min_session_s, min(self.max_session_s, room))

    def next_gap(self, elapsed_s: float, completed: int, rng: random.Random | None = None) -> float | None:
        """Idle gap before the next session, or None if no further session would fit."""
        rng = rng or random
        if self.max_sessions and completed >= self.max_sessions:
            return None
        gap = rng.uniform(self.gap_min_s, self.gap_max_s) if self.gap_max_s else 0.0
        if self.remaining(elapsed_s + gap) - self.overhead_s < self.min_session_s:
            gap = self.gap_min_s   # try the shortest allowed gap before giving up
            if self.remaining(elapsed_s + gap) - self.overhead_s < self.min_session_s:
                return None
        return gap

    def estimate_sessions(self) -> int | None:
        """Rough number of sessions that fit (None = unbounded)."""
        if not self.total_duration_s:
            return self.max_sessions or None
        avg = (self.min_session_s + self.max_session_s) / 2 + self.overhead_s
        gap = (self.gap_min_s + self.gap_max_s) / 2
        n = max(0, int((self.total_duration_s + gap) // (avg + gap)))
        if n == 0 and self.total_duration_s >= self.min_session_s + self.overhead_s:
            n = 1
        return min(n, self.max_sessions) if self.max_sessions else n
