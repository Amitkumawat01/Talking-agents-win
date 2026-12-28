"""Exponential backoff + rate-limit (429 / RESOURCE_EXHAUSTED) detection."""
from __future__ import annotations

import random

_RATE_LIMIT_MARKERS = ("429", "resource_exhausted", "resource exhausted", "quota", "rate limit",
                       "rate-limit", "too many requests")


def is_rate_limit(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429:
        return True
    text = f"{type(exc).__name__} {getattr(exc, 'status', '')} {exc}".lower()
    return any(m in text for m in _RATE_LIMIT_MARKERS)


class Backoff:
    def __init__(self, base_s: float = 2.0, max_s: float = 120.0, factor: float = 2.0, jitter: float = 0.25):
        self.base_s, self.max_s, self.factor, self.jitter = base_s, max_s, factor, jitter
        self.attempt = 0

    def next_delay(self, rate_limited: bool = False) -> float:
        # Quota errors start higher: hammering a 429 only burns more of the free quota.
        base = self.base_s * (4 if rate_limited else 1)
        delay = min(self.max_s, base * self.factor ** self.attempt)
        self.attempt += 1
        return delay * (1 + random.uniform(-self.jitter, self.jitter))

    def reset(self) -> None:
        self.attempt = 0
