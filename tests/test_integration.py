"""End-to-end tests of the new run features with real Chromium + a fake Zencastr studio + fake Gemini agents.

Slow (~4 min) and needs Playwright's Chromium, so they only run with:  RUN_INTEGRATION=1 pytest tests/test_integration.py
"""
import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_zencastr import make_app  # noqa: E402

from talking_agents import orchestrator as orch_mod  # noqa: E402
from talking_agents.audio import tone  # noqa: E402
from talking_agents.config import load_config  # noqa: E402
from talking_agents.dashboard import serve  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("RUN_INTEGRATION") != "1", reason="set RUN_INTEGRATION=1")
FAKE_PORT = 8899


class FakeGemini:
    """Stands in for GeminiAgent: 'speaks' a tone whenever it gets a director note."""
    script: dict = {}            # (session_no, agent_id) -> {"rate_limit_after": s, "say": text}
    session_no = 0
    log: list = []

    def __init__(self, agent_id, name, friend, key, voice, cfg, on_audio=None, on_interrupted=None,
                 on_transcript=None, on_rate_limit=None):
        self.agent_id, self.name, self.friend, self.voice, self.api_key = agent_id, name, friend, voice, key
        self.on_audio, self.on_transcript, self.on_rate_limit = on_audio, on_transcript, on_rate_limit
        self.status, self.rate_limit_hits, self.speaking_until, self.last_speech = "idle", 0, 0.0, 0.0
        self.system_instruction = None
        self.texts: list = []
        self._timer = None

    @property
    def connected(self):
        return self.status == "connected"

    def is_speaking(self, now=None):
        return (now or time.monotonic()) < self.speaking_until

    def set_api_key(self, key):
        self.api_key = key

    def start(self, topic, fresh=True):
        self.status = "connected"
        if self.agent_id == "agent_a" and fresh:
            FakeGemini.session_no += 1
        FakeGemini.log.append(("start", FakeGemini.session_no, self.agent_id, self.api_key, self.name))
        plan = FakeGemini.script.get((FakeGemini.session_no, self.agent_id), {})
        if "rate_limit_after" in plan:
            self._timer = asyncio.get_running_loop().call_later(plan["rate_limit_after"], self._hit_limit)

    def _hit_limit(self):
        self.rate_limit_hits += 1
        self.status = "backoff"
        self.on_rate_limit(self.agent_id, "429 RESOURCE_EXHAUSTED: GenerateRequestsPerDay quota exceeded")

    async def stop(self):
        if self._timer:
            self._timer.cancel()
        self.status = "stopped"

    def request_reconnect(self):
        pass

    def send_audio(self, pcm):
        pass

    def send_text(self, text, turn_complete=True):
        self.texts.append((FakeGemini.session_no, text, turn_complete))
        if not turn_complete:
            return
        pcm = tone(440, 1.5, 24000)
        now = time.monotonic()
        self.speaking_until = max(now, self.speaking_until) + 1.5
        self.last_speech = self.speaking_until
        for i in range(0, len(pcm), 4800):
            self.on_audio(self.agent_id, pcm[i:i + 4800])
        said = FakeGemini.script.get((FakeGemini.session_no, self.agent_id), {}).get("say", "haan yaar, aur bata")
        self.on_transcript(self.agent_id, said)


def base_cfg(tmp_path):
    cfg = load_config(cli={("browser", "channel"): os.environ.get("TA_TEST_CHANNEL", "chromium"),
                           ("browser", "headless"): True,
                           ("browser", "join_timeout_s"): 40})
    cfg["room_url"] = f"http://127.0.0.1:{FAKE_PORT}/room"
    cfg["browser"]["setup_url"] = f"http://127.0.0.1:{FAKE_PORT}/login"
    cfg["api_keys"] = ["test-key-AAAA", "test-key-BBBB", "test-key-CCCC"]
    cfg["keys"]["state_file"] = str(tmp_path / "keys.json")
    for a in ("agent_a", "agent_b"):
        cfg["agents"][a]["profile_dir"] = str(tmp_path / "profiles" / a)
    cfg["silence"]["step_s"] = 4
    cfg["session"].update({"wrap_up_s": 6, "record_delay_after_join_s": 10, "presence_name_fallback_s": 60})
    return cfg


class Http:
    """Minimal async JSON client on urllib (no extra dependency)."""

    class _Resp:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    def __init__(self, base):
        self.base = base

    async def _call(self, method, path, body=None):
        import json
        import urllib.error
        import urllib.request

        def go():
            data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
            req = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                return json.loads(e.read())
        return self._Resp(await asyncio.get_running_loop().run_in_executor(None, go))

    async def get(self, path):
        return await self._call("GET", path)

    async def post(self, path, json=None):
        return await self._call("POST", path, json)


def by(events, typ, who=None):
    return [e for e in events if e["type"] == typ and (who is None or e.get("who") == who)]


def test_full_run_presence_durations_gaps_keys_bye(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_mod, "GeminiAgent", FakeGemini)
    FakeGemini.session_no, FakeGemini.log = 0, []
    FakeGemini.script = {
        (1, "agent_a"): {"say": "accha chalo bye, baad mein baat karte hain"},   # early goodbye in session 1
        (2, "agent_a"): {"rate_limit_after": 6},                                 # key dies mid-session 2
    }
    cfg = base_cfg(tmp_path)
    cfg["session"].update({"min_session_s": 15, "max_session_s": 20, "total_duration_s": 150,
                           "gap_min_s": 3, "gap_max_s": 6, "overhead_estimate_s": 20})
    names = list(cfg["browser"]["display_names"].values())
    app, events = make_app(names, join_delays={cfg["browser"]["display_names"]["agent_b"]: 15})

    async def scenario():
        server, task = await serve(app, FAKE_PORT, "fake zencastr")
        try:
            orch = orch_mod.Orchestrator(cfg, record=True, muted=True)
            await asyncio.wait_for(orch.run(), timeout=400)
            return orch
        finally:
            server.should_exit = True
            await task          # release the port before the next test

    orch = asyncio.run(scenario())
    host, guest = cfg["browser"]["display_names"]["agent_a"], cfg["browser"]["display_names"]["agent_b"]
    joined_b = by(events, "joined", guest)[0]["t"]
    starts, stops, uploads = by(events, "record_start", host), by(events, "record_stop", host), by(events, "upload_done", host)

    # 1. recording only starts >= 10 s after the guest really joined
    assert starts[0]["t"] >= joined_b + 10, (starts[0]["t"] - joined_b)
    # 6/8. several sessions, each recorded, stopped and uploaded; lengths within min..max (+ wrap-up)
    assert orch.sessions_completed == len(starts) == len(stops) == len(uploads) >= 3
    durations = [stp["t"] - st["t"] for st, stp in zip(starts, stops)]
    assert 15 <= durations[0] <= 20 + 6 + 3, durations
    # gaps: next recording starts after upload + idle gap (3-6 s) + presence delay (10 s)
    for up, nxt in zip(uploads, starts[1:]):
        assert nxt["t"] - up["t"] >= 3 + 10 - 0.5
    # total budget respected (run time measured from the start of session planning)
    assert orch.run_elapsed() <= 150 + 30
    # 5. key exhausted mid-session 2 -> session 2 ended early, recording stopped+uploaded, new key next session
    assert durations[1] < 15, durations
    s2_keys = {k for (ev, n, a, k, _) in FakeGemini.log if ev == "start" and n == 2 and a == "agent_a"}
    s3_keys = {k for (ev, n, a, k, _) in FakeGemini.log if ev == "start" and n == 3}
    assert s2_keys and s2_keys.isdisjoint(s3_keys)
    assert any(k["status"] != "available" for k in orch.keypool.summary())
    # 3. early bye in session 1 -> the friend was told to keep going
    assert orch.bye_nudges >= 1
    # 2. random personas per session
    names_used = {(n, name) for (ev, n, a, k, name) in FakeGemini.log if ev == "start"}
    assert len({name for _, name in names_used}) >= 3
    # clean shutdown: both left the call
    assert by(events, "leave", host) and by(events, "leave", guest)
    assert orch.phase == "done"


def test_ui_start_stop_and_login(tmp_path, monkeypatch):
    from talking_agents.controller import Controller
    monkeypatch.setattr(orch_mod, "GeminiAgent", FakeGemini)
    FakeGemini.session_no, FakeGemini.log, FakeGemini.script = 0, [], {}
    cfg = base_cfg(tmp_path)
    names = list(cfg["browser"]["display_names"].values())
    app, events = make_app(names)
    host = cfg["browser"]["display_names"]["agent_a"]
    url = f"http://127.0.0.1:{cfg['ports']['dashboard']}"

    async def wait_for(pred, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if await pred():
                return True
            await asyncio.sleep(0.3)
        return False

    async def scenario():
        server, server_task = await serve(app, FAKE_PORT, "fake zencastr")
        ctl = Controller(cfg, settings_file=tmp_path / "ui.json")
        ui = asyncio.create_task(ctl.serve_forever(open_browser=False))
        await asyncio.sleep(0.5)
        http = Http(url)
        if True:
            # 9. login buttons open the profile's Chrome window on the login page
            assert (await http.post("/api/control/login/agent_a")).json() == {"ok": True}
            assert (await http.post("/api/control/login/agent_b")).json() == {"ok": True}
            st = (await http.get("/api/state")).json()
            assert sorted(st["controls"]["login_open"]) == ["agent_a", "agent_b"]
            assert len(by(events, "login_page")) == 2
            # 9. room URL from the UI + 4. Start (closes login windows, they share the profiles)
            body = {"room_url": cfg["room_url"], "min_session_s": 60, "max_session_s": 90, "total_duration_s": 0,
                    "gap_min_s": 2, "gap_max_s": 3, "max_sessions": 0, "record": True}
            assert (await http.post("/api/control/start", json=body)).json() == {"ok": True}
            assert (await http.get("/api/state")).json()["controls"]["login_open"] == []

            async def recording():
                return (await http.get("/api/state")).json()["recording"]
            assert await wait_for(recording, 90), "recording never started"
            await asyncio.sleep(3)
            # 4. Stop: stop recording -> upload -> leave -> close
            assert (await http.post("/api/control/stop")).json() == {"ok": True}

            async def finished():
                return not (await http.get("/api/state")).json()["controls"]["running"]
            assert await wait_for(finished, 90), "run did not stop"
            final = (await http.get("/api/state")).json()
            # Start again works after a stop (ports/profiles released)
            assert (await http.post("/api/control/start", json=body)).json() == {"ok": True}
            assert await wait_for(recording, 90)
            assert (await http.post("/api/control/stop")).json() == {"ok": True}
            assert await wait_for(finished, 90)
        ui.cancel()
        try:
            await ui
        except asyncio.CancelledError:
            pass
        server.should_exit = True
        await server_task
        return final

    final = asyncio.run(scenario())
    assert final["phase"] == "stopped by user" and final["recording"] is False
    seq = [e["type"] for e in events if e.get("who") == host and e["type"] in
           ("record_start", "record_stop", "upload_done", "leave")]
    assert seq == ["record_start", "record_stop", "upload_done", "leave"] * 2, seq
