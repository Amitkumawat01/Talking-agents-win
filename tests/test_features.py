"""Unit tests for: planner (min/max/total/gaps), key pool, persona catalog, bye guard, UI controller API."""
import asyncio
import random
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from talking_agents import personas  # noqa: E402
from talking_agents.catalog import PERSONAS, TOPICS  # noqa: E402
from talking_agents.config import collect_api_keys, load_config  # noqa: E402
from talking_agents.keys import KeyPool, next_daily_reset  # noqa: E402
from talking_agents.planner import Plan, parse_duration  # noqa: E402


# ------------------------------------------------------------ durations / planner
@pytest.mark.parametrize("raw, secs", [(90, 90), ("90", 90), ("45s", 45), ("20m", 1200), ("2h", 7200),
                                       ("1h30m", 5400), ("1.5h", 5400), ("", 0)])
def test_parse_duration(raw, secs):
    assert parse_duration(raw) == secs


def test_parse_duration_rejects_garbage():
    with pytest.raises(ValueError):
        parse_duration("ten minutes")


def simulate(plan: Plan, seed=1, overhead=0.0):
    """Walk the planner like Orchestrator.run does; returns (lengths, gaps, total time)."""
    rng = random.Random(seed)
    t, lengths, gaps = 0.0, [], []
    while True:
        length = plan.next_session_length(t, len(lengths), rng)
        if length is None:
            break
        lengths.append(length)
        t += length + overhead
        gap = plan.next_gap(t, len(lengths), rng)
        if gap is None:
            break
        gaps.append(gap)
        t += gap
    return lengths, gaps, t


def test_plan_fills_total_duration_with_random_lengths_and_gaps():
    plan = Plan(min_session_s=600, max_session_s=900, total_duration_s=7200, gap_min_s=30, gap_max_s=120,
                overhead_s=60)
    for seed in range(20):
        lengths, gaps, t = simulate(plan, seed, overhead=60)
        assert all(600 <= x <= 900 for x in lengths)
        assert all(30 <= g <= 120 for g in gaps)
        assert t <= 7200 + 1                        # never overruns the budget
        assert 7200 - t < 600 + 60 + 120 + 1        # and no room was left for another session
        assert len(lengths) >= 6


def test_plan_max_sessions_cap_and_unbounded():
    plan = Plan(min_session_s=60, max_session_s=60, total_duration_s=0, max_sessions=3, overhead_s=0)
    assert len(simulate(plan)[0]) == 3
    unbounded = Plan(min_session_s=60, max_session_s=60, overhead_s=0)
    assert unbounded.next_session_length(10 ** 9, 10 ** 6) == 60     # runs until Stop
    assert unbounded.estimate_sessions() is None


def test_plan_last_session_shrinks_to_fit():
    plan = Plan(min_session_s=100, max_session_s=1000, total_duration_s=500, overhead_s=0)
    assert 100 <= plan.next_session_length(250, 0, random.Random(3)) <= 250


def test_plan_from_config_and_legacy_keys():
    p = Plan.from_config({"min_session_s": "10m", "max_session_s": "15m", "total_duration_s": "2h",
                          "gap_min_s": "30s", "gap_max_s": "2m"})
    assert (p.min_session_s, p.max_session_s, p.total_duration_s, p.gap_min_s, p.gap_max_s) == (600, 900, 7200, 30, 120)
    assert 5 <= p.estimate_sessions() <= 8
    legacy = Plan.from_config({"min_duration_s": 300, "target_sessions": 4, "gap_between_sessions_s": 10})
    assert (legacy.min_session_s, legacy.max_session_s, legacy.max_sessions, legacy.gap_min_s) == (300, 300, 4, 10)
    with pytest.raises(ValueError):
        Plan(min_session_s=600, max_session_s=600, total_duration_s=300).validate()


# ------------------------------------------------------------ API keys
def test_collect_api_keys_all_styles():
    env = {"GEMINI_API_KEYS": "k1, k2\nk3", "GEMINI_API_KEY_1": "k4", "GEMINI_API_KEY_9": "k2",
           "GEMINI_API_KEY_A": "kA", "GEMINI_API_KEY_B": "your-key-for-meera"}
    assert collect_api_keys(env) == ["k1", "k2", "k3", "k4", "kA"]


def test_load_config_pool_feeds_agents(tmp_path, monkeypatch):
    for v in ("GEMINI_API_KEY_A", "GEMINI_API_KEY_B", "GEMINI_API_KEYS"):
        monkeypatch.delenv(v, raising=False)
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEYS=aaa1,bbb2,ccc3\n")
    cfg = load_config(env_path=env)
    assert cfg["api_keys"] == ["aaa1", "bbb2", "ccc3"]
    assert cfg["secrets"] == {"agent_a": "aaa1", "agent_b": "bbb2"}


def test_key_pool_rotation_and_exhaustion(tmp_path):
    state = tmp_path / "keys.json"
    pool = KeyPool([f"key-{i:04d}" for i in range(4)], state, cooldown_s=600)
    first = pool.take(2)
    assert len(set(first)) == 2
    second = pool.take(2)
    assert set(second).isdisjoint(first)                       # least recently used first
    pool.mark_exhausted(first[0], "429 RESOURCE_EXHAUSTED: GenerateRequestsPerDay quota exceeded")
    pool.mark_exhausted(first[1], "429 Too Many Requests")    # per-minute style -> cooldown
    avail = {k.key for k in pool.available()}
    assert avail == set(second)
    daily = next(k for k in pool.keys if k.key == first[0])
    assert daily.reason == "daily quota" and daily.exhausted_until == pytest.approx(next_daily_reset(), abs=5)
    cool = next(k for k in pool.keys if k.key == first[1])
    assert cool.reason == "rate limited" and cool.exhausted_until == pytest.approx(time.time() + 600, abs=5)
    # persisted (hashed ids only) and reloaded by a new pool, e.g. after an app restart
    assert "key-0" not in state.read_text()
    again = KeyPool([f"key-{i:04d}" for i in range(4)], state)
    assert {k.key for k in again.available()} == set(second)
    # one key left -> both agents share it; none left -> None
    pool.mark_exhausted(second[0], "quota per day")
    assert pool.take(2) == [second[1], second[1]]
    pool.mark_exhausted(second[1], "quota per day")
    assert pool.take(2) is None
    assert all(s["status"] != "available" for s in pool.summary())


# ------------------------------------------------------------ personas / topics / bye guard
def test_catalog_size_and_variety():
    assert [p["name"] for p in PERSONAS] == ["Kabir", "Naina"]
    assert len(TOPICS) == 200 and len(set(TOPICS)) == len(TOPICS)
    assert len(personas.topic_pool(["road trips", "my own topic"])) == len(TOPICS) + 1


def test_pick_pair_distinct_and_gender_voices():
    for seed in range(50):
        a, b, rel = personas.pick_pair(random.Random(seed))
        assert a["name"] != b["name"] and a["voice"] != b["voice"]
        assert a["voice"] in personas.VOICES[a["gender"]] and b["voice"] in personas.VOICES[b["gender"]]
        prompt = personas.session_prompt(a, b, "chai vs coffee", rel, 12.4)
        assert a["name"] in prompt and b["name"] in prompt and "12 minutes" in prompt and "NEVER say goodbye" in prompt


@pytest.mark.parametrize("text, bye", [
    ("chalo bye yaar, kal milte hain", True), ("Theek hai, take care!", True), ("अच्छा, बाय!", True),
    ("main chalta hoon ab", True), ("byepass pe traffic tha", False), ("Tata Nano yaad hai?", False),
    ("haan yaar, biryani best hai", False)])
def test_goodbye_detection(text, bye):
    assert personas.is_goodbye(text) is bye


def make_orch(tmp_path, **session):
    from talking_agents.orchestrator import Orchestrator
    cfg = load_config()
    cfg["api_keys"] = ["kkkk1111", "kkkk2222", "kkkk3333"]
    cfg["keys"]["state_file"] = str(tmp_path / "k.json")
    cfg["session"].update(session)
    return Orchestrator(cfg, record=False, muted=True)


class FakeAgent:
    def __init__(self):
        self.texts = []

    def send_text(self, text, turn_complete=True):
        self.texts.append((text, turn_complete))


def test_early_bye_guard_pulls_conversation_back(tmp_path):
    orch = make_orch(tmp_path)
    fa, fb = FakeAgent(), FakeAgent()
    orch.agents = {"agent_a": fa, "agent_b": fb}
    orch.names = {"agent_a": "Kabir", "agent_b": "Naina"}
    orch.topic = "road trips"
    orch.session_running = True
    orch._on_transcript("agent_a", "Accha chalo, bye! Kal baat karte hain.")
    assert len(fb.texts) == 1 and "Do NOT say bye" in fb.texts[0][0] and fb.texts[0][1] is True
    assert fa.texts == [(personas.no_bye_reminder(), False)]          # context only, no reply
    orch._on_transcript("agent_b", "bye bye")                          # within 15 s cooldown: ignored
    assert len(fa.texts) == 1 and orch.bye_nudges == 1
    orch._wrapping = True                                              # during wrap-up bye is expected
    orch._last_bye_nudge = 0
    orch._on_transcript("agent_b", "bye!")
    assert len(fa.texts) == 1


def test_rate_limit_callback_parks_key(tmp_path):
    orch = make_orch(tmp_path)
    orch.agents["agent_a"].set_api_key("kkkk1111")
    orch._on_rate_limit("agent_a", "429 RESOURCE_EXHAUSTED per day")
    assert "agent_a" in orch._limited
    assert {k.key for k in orch.keypool.available()} == {"kkkk2222", "kkkk3333"}


def test_random_personas_assigned_per_session(tmp_path):
    orch = make_orch(tmp_path)
    orch.topic = "gaming"
    orch._assign_personas(600)
    a, b = orch.agents["agent_a"], orch.agents["agent_b"]
    assert a.name != b.name and a.friend == b.name and b.friend == a.name
    assert "10 minutes" in a.system_instruction and b.name in a.system_instruction
    fixed = make_orch(tmp_path, random_personas=False)
    fixed.topic = "gaming"
    fixed._assign_personas(600)
    assert fixed.agents["agent_a"].name == fixed.cfg["agents"]["agent_a"]["name"]


# ------------------------------------------------------------ UI controller API
class FakeOrch:
    instances = []

    def __init__(self, cfg, record=True, muted=False, dashboard=None):
        self.cfg, self.record, self.stopping = cfg, record, False
        self.stop_event = asyncio.Event()
        FakeOrch.instances.append(self)

    async def run(self):
        await self.stop_event.wait()
        await asyncio.sleep(0.05)          # "stop recording + upload + close"

    def request_stop(self):
        self.stopping = True
        self.stop_event.set()

    def snapshot(self):
        return {"phase": "stopping" if self.stopping else "live", "keys": []}


def test_controller_start_stop_settings(tmp_path, monkeypatch):
    import talking_agents.orchestrator as orch_mod
    from talking_agents.controller import Controller
    monkeypatch.setattr(orch_mod, "Orchestrator", FakeOrch)
    cfg = load_config()
    cfg["api_keys"] = ["k1"]
    cfg["room_url"] = ""
    ctl = Controller(cfg, settings_file=tmp_path / "ui.json")
    with TestClient(ctl.dashboard.app) as client:
        st = client.get("/api/state").json()
        assert st["controls"]["enabled"] and not st["controls"]["running"]
        r = client.post("/api/control/start", json={"room_url": ""})
        assert r.status_code == 400 and "room URL" in r.json()["error"]
        r = client.post("/api/control/start", json={"room_url": "https://zencastr.com/z/abc", "min_session_s": 120,
                                                    "max_session_s": 60})
        assert r.status_code == 400 and "maximum session" in r.json()["error"]
        body = {"room_url": "https://zencastr.com/z/abc", "min_session_s": 300, "max_session_s": 600,
                    "total_duration_s": 3600, "gap_min_s": 10, "gap_max_s": 40, "max_sessions": 0, "record": True,
                    "agent_a": {"name": "Aarav", "gender": "Male", "voice": "Charon", "tone": "Warm",
                                "description": "a warm software engineer who tells practical stories."},
                    "agent_b": {"name": "Meera", "gender": "Female", "voice": "Kore", "tone": "Funny",
                                "description": "a funny teacher who makes every topic relatable."}}
        assert client.post("/api/control/start", json=body).json() == {"ok": True}
        for _ in range(50):
            if client.get("/api/state").json()["controls"]["running"]:
                break
            time.sleep(0.02)
        run_cfg = FakeOrch.instances[-1].cfg
        assert run_cfg["room_url"] == "https://zencastr.com/z/abc"
        assert (run_cfg["session"]["min_session_s"], run_cfg["session"]["total_duration_s"]) == (300, 3600)
        assert run_cfg["session"]["random_personas"] is False
        assert run_cfg["agents"]["agent_a"]["name"] == "Aarav"
        assert run_cfg["agents"]["agent_a"]["gender"] == "Male"
        assert run_cfg["agents"]["agent_a"]["voice"] == "Charon"
        assert run_cfg["agents"]["agent_b"]["name"] == "Meera"
        assert run_cfg["agents"]["agent_b"]["gender"] == "Female"
        assert "teacher" in run_cfg["agents"]["agent_b"]["description"]
        assert client.post("/api/control/start", json=body).status_code == 400      # already running
        assert client.post("/api/control/login/agent_a").status_code == 400         # profile busy
        assert client.post("/api/control/stop").json() == {"ok": True}
        for _ in range(100):
            if not client.get("/api/state").json()["controls"]["running"]:
                break
            time.sleep(0.02)
        assert not client.get("/api/state").json()["controls"]["running"]
        assert client.post("/api/control/stop").status_code == 400                  # nothing running
    # settings persisted for next launch
    ctl2 = Controller(cfg, settings_file=tmp_path / "ui.json")
    assert ctl2.settings["room_url"] == "https://zencastr.com/z/abc" and ctl2.settings["gap_max_s"] == 40


def test_controls_absent_in_cli_mode():
    from talking_agents.dashboard import Dashboard
    with TestClient(Dashboard(lambda: {}).app) as client:
        assert client.post("/api/control/stop").status_code == 404
