"""Silence-recovery state machine.

  silence >= 1*step  -> FOLLOW_UP     (ask one agent for a follow-up question)
  silence >= 2*step  -> SWITCH_TOPIC  (ask one agent to move to a new topic)
  silence >= 3*step  -> RECONNECT     (reconnect that agent's Gemini session)

Any speech resets the machine. After RECONNECT the cycle restarts from zero.
Pure logic (no I/O) so it is unit-testable.
"""
from __future__ import annotations

from enum import Enum


class SilenceState(str, Enum):
    ACTIVE = "active"
    FOLLOW_UP = "follow_up_prompted"
    SWITCH_TOPIC = "topic_switch_prompted"
    RECONNECT = "reconnecting"


_ORDER = [SilenceState.ACTIVE, SilenceState.FOLLOW_UP, SilenceState.SWITCH_TOPIC, SilenceState.RECONNECT]


class SilenceMonitor:
    def __init__(self, step_s: float = 8.0):
        self.step_s = step_s
        self.state = SilenceState.ACTIVE
        self._baseline = 0.0   # silence is measured from max(last speech, baseline)

    def reset(self, now: float) -> None:
        self.state = SilenceState.ACTIVE
        self._baseline = now

    def silence_s(self, last_speech: float, now: float) -> float:
        return max(0.0, now - max(last_speech, self._baseline))

    def update(self, last_speech: float, now: float) -> SilenceState | None:
        """Feed the time of the last detected speech; returns a new action to take, or None."""
        silence = self.silence_s(last_speech, now)
        if silence < self.step_s:
            self.state = SilenceState.ACTIVE
            return None
        level = min(int(silence // self.step_s), 3)
        target = _ORDER[level]
        if _ORDER.index(target) <= _ORDER.index(self.state):
            return None
        # Never skip a step: escalate one level at a time.
        self.state = _ORDER[_ORDER.index(self.state) + 1]
        if self.state is SilenceState.RECONNECT:
            self._baseline = now  # restart the cycle after the reconnect
            self.state = SilenceState.ACTIVE
            return SilenceState.RECONNECT
        return self.state
