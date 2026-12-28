import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from talking_agents.audio import duration_s, resample, rms, tone, tone_ratio  # noqa: E402
from talking_agents.backoff import Backoff, is_rate_limit  # noqa: E402
from talking_agents.bridge import Bridge  # noqa: E402
from talking_agents.config import load_config  # noqa: E402
from talking_agents.dashboard import Dashboard  # noqa: E402
from talking_agents.personas import pick_topic, system_prompt  # noqa: E402
from talking_agents.silence import SilenceMonitor, SilenceState  # noqa: E402


# ------------------------------------------------------------ silence state machine
def run_monitor(mon, last_speech, times):
    return {t: mon.update(last_speech, t) for t in times}


def test_silence_escalates_8_16_24():
    mon = SilenceMonitor(8)
    mon.reset(0)
    acts = run_monitor(mon, 0, [x * 0.5 for x in range(0, 60)])
    fired = [(t, a) for t, a in acts.items() if a]
    assert fired == [(8.0, SilenceState.FOLLOW_UP), (16.0, SilenceState.SWITCH_TOPIC), (24.0, SilenceState.RECONNECT)]


def test_silence_resets_on_speech():
    mon = SilenceMonitor(8)
    mon.reset(0)
    assert mon.update(0, 9) is SilenceState.FOLLOW_UP
    assert mon.update(10, 11) is None and mon.state is SilenceState.ACTIVE   # someone spoke at t=10
    assert mon.update(10, 18) is SilenceState.FOLLOW_UP                     # 8 s after that speech


def test_silence_cycle_restarts_after_reconnect():
    mon = SilenceMonitor(8)
    mon.reset(0)
    for t in (8, 16, 24):
        mon.update(0, t)
    assert mon.update(0, 31) is None
    assert mon.update(0, 32) is SilenceState.FOLLOW_UP


def test_silence_never_skips_steps():
    mon = SilenceMonitor(8)
    mon.reset(0)
    assert mon.update(0, 30) is SilenceState.FOLLOW_UP
    assert mon.update(0, 30.1) is SilenceState.SWITCH_TOPIC
    assert mon.update(0, 30.2) is SilenceState.RECONNECT


# ------------------------------------------------------------ backoff
class FakeAPIError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


@pytest.mark.parametrize("exc, expected", [
    (FakeAPIError(429, "Too many"), True),
    (Exception("1011 RESOURCE_EXHAUSTED: quota exceeded"), True),
    (Exception("You exceeded your current quota"), True),
    (Exception("connection reset"), False),
])
def test_rate_limit_detection(exc, expected):
    assert is_rate_limit(exc) is expected


def test_backoff_grows_and_caps():
    b = Backoff(base_s=2, max_s=30, jitter=0)
    assert [b.next_delay() for _ in range(6)] == [2, 4, 8, 16, 30, 30]
    b.reset()
    assert b.next_delay(rate_limited=True) == 8


# ------------------------------------------------------------ audio
def test_resample_and_tone_detection():
    t24 = tone(440, 1.0, 24000)
    t16 = resample(t24, 24000, 16000)
    assert abs(duration_s(t16, 16000) - 1.0) < 0.01
    assert tone_ratio(t16, 440, 16000) > 0.9
    assert tone_ratio(t16, 1000, 16000) < 0.05
    assert 0.25 < rms(t16) < 0.3
    assert rms(bytes(3200)) == 0.0


# ------------------------------------------------------------ config
def test_config_layers(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TARGET_SESSIONS=7\nTOTAL_DURATION=2h\nGEMINI_API_KEY_A=ka\nZENCASTR_ROOM_URL=https://x/room\n")
    for var in ("TARGET_SESSIONS", "TOTAL_DURATION", "GEMINI_API_KEY_A", "ZENCASTR_ROOM_URL", "MIN_SESSION_DURATION",
                "GEMINI_API_KEYS", "GEMINI_API_KEY_B"):
        monkeypatch.delenv(var, raising=False)
    cfg = load_config(env_path=env, cli={("session", "min_session_s"): 300, ("silence", "step_s"): None})
    assert cfg["session"]["max_sessions"] == 7             # from .env
    assert cfg["session"]["total_duration_s"] == "2h"      # from .env (parsed by the planner)
    assert cfg["session"]["min_session_s"] == 300          # from CLI
    assert cfg["silence"]["step_s"] == 8                   # yaml default kept (CLI None)
    assert cfg["secrets"]["agent_a"] == "ka" and cfg["room_url"] == "https://x/room"


def test_personas():
    p = system_prompt("Aarav", "Meera", "food")
    assert "Meera" in p and "food" in p and "Hinglish" in p
    assert pick_topic(["a", "b"], exclude="a") == "b"


# ------------------------------------------------------------ bridge + dashboard servers
def test_bridge_roundtrip():
    got = []
    bridge = Bridge(["agent_a"], on_pcm=lambda a, pcm: got.append((a, pcm)))
    with TestClient(bridge.app) as client, client.websocket_connect("/ws/agent_a") as ws:
        ws.send_text(json.dumps({"type": "hello", "url": "https://zencastr/x"}))
        ws.send_text(json.dumps({"type": "pc", "id": 1, "ice": "connected", "conn": "connected"}))
        ws.send_bytes(b"\x01\x00" * 160)
        ws.send_text(json.dumps({"type": "gum", "audio": True, "video": False}))
        ch = bridge.channels["agent_a"]
        import time
        for _ in range(50):
            if ch.gum_called:
                break
            time.sleep(0.02)
        assert ch.connected and ch.rtc_state() == "connected" and ch.gum_called
        assert got == [("agent_a", b"\x01\x00" * 160)]
        bridge.send_pcm("agent_a", b"\x02\x00" * 10)
        assert ws.receive_bytes() == b"\x02\x00" * 10
        bridge.clear("agent_a")
        assert json.loads(ws.receive_text()) == {"type": "clear"}
    assert not bridge.channels["agent_a"].connected


def test_failed_rtc_detection():
    bridge = Bridge(["agent_a"])
    ch = bridge.channels["agent_a"]
    assert not ch.has_failed_rtc()
    ch.pcs = {1: {"ice": "failed", "conn": "failed"}, 2: {"ice": "closed", "conn": "closed"}}
    assert ch.has_failed_rtc()
    ch.pcs[3] = {"ice": "connected", "conn": "connected"}
    assert not ch.has_failed_rtc()


def test_dashboard_state_and_mute():
    dash = Dashboard(lambda: {"phase": "x"}, muted=True)
    with TestClient(dash.app) as client:
        assert "Talking-Agents" in client.get("/").text
        assert client.get("/api/state").json() == {"phase": "x", "muted": True}
        assert client.post("/api/mute", json={"muted": False}).json() == {"muted": False}
        with client.websocket_connect("/ws/state") as ws:
            assert ws.receive_json()["muted"] is False
