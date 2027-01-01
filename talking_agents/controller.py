"""UI mode: the dashboard stays up and drives runs (Start / Stop / Login / room URL / durations)."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import webbrowser

from .config import ROOT
from .dashboard import Dashboard, serve
from .keys import KeyPool
from .planner import Plan, parse_duration

log = logging.getLogger("controller")
SETTINGS_FILE = ROOT / "ui_settings.json"
_FIELDS = ("min_session_s", "max_session_s", "total_duration_s", "gap_min_s", "gap_max_s", "max_sessions")
_PERSONAS = {
    "agent_a": {
        "name": "Kabir",
        "gender": "Male",
        "voice": "Puck",
        "tone": "Dramatic",
        "description": "a 24-year-old from Mumbai. You are dramatic, crack jokes and have a local train story for everything.",
    },
    "agent_b": {
        "name": "Naina",
        "gender": "Female",
        "voice": "Aoede",
        "tone": "Calm",
        "description": "a 26-year-old from Jaipur who loves road trips and street food. You are calm, sharp and a little sarcastic, you notice small details, and you enjoy catching your friend exaggerating.",
    },
}
_VOICE_OPTIONS = ("Puck", "Charon", "Fenrir", "Orus", "Aoede", "Kore", "Leda", "Zephyr")
_MALE_VOICE_OPTIONS = ("Puck", "Charon", "Fenrir", "Orus")
_FEMALE_VOICE_OPTIONS = ("Aoede", "Kore", "Leda", "Zephyr")
_GENDER_OPTIONS = ("Male", "Female", "Non-binary")
_TONE_OPTIONS = ("Dramatic", "Calm", "Friendly", "Funny", "Sarcastic", "Professional", "Warm", "Energetic")


class Controller:
    def __init__(self, cfg: dict, muted: bool = False, settings_file=SETTINGS_FILE):
        self.base_cfg = cfg
        self.settings_file = settings_file
        self.dashboard = Dashboard(self.snapshot, muted=muted, controls=self)
        self.orch = None
        self.task: asyncio.Task | None = None
        self.last_error = ""
        self._last_snapshot: dict | None = None
        self._logins: dict = {}            # agent -> Profile (login window)
        self._pw_cm = None
        self._pw = None
        self.settings = self._load_settings()
        self._keys_view = self._make_keypool()

    # ------------------------------------------------------------ settings
    def _load_settings(self) -> dict:
        s = self.base_cfg["session"]
        out = {"room_url": self.base_cfg.get("room_url", ""), "record": bool(s.get("record", True))}
        for f in _FIELDS:
            out[f] = parse_duration(s.get(f, 0)) if f != "max_sessions" else int(s.get(f, 0) or 0)
        for agent in ("agent_a", "agent_b"):
            configured = self.base_cfg["agents"][agent]
            out[agent] = {
                "name": str(configured.get("name", _PERSONAS[agent]["name"])).strip(),
                "gender": str(configured.get("gender", _PERSONAS[agent]["gender"])).strip(),
                "voice": str(configured.get("voice", _PERSONAS[agent]["voice"])).strip(),
                "tone": str(configured.get("tone", _PERSONAS[agent]["tone"])).strip(),
                "description": str(configured.get("description", _PERSONAS[agent]["description"])).strip(),
            }
        if self.settings_file.exists():
            try:
                saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
                out.update({k: v for k, v in saved.items() if k in out})
                for agent in ("agent_a", "agent_b"):
                    if isinstance(saved.get(agent), dict):
                        out[agent].update(saved[agent])
            except Exception:
                pass
        return out

    def get_settings(self) -> dict:
        return dict(self.settings)

    def _make_keypool(self) -> KeyPool:
        k = self.base_cfg.get("keys", {})
        keys = self.base_cfg.get("api_keys") or [v for v in self.base_cfg["secrets"].values() if v]
        return KeyPool(keys, ROOT / k["state_file"] if k.get("state_file") else None, k.get("cooldown_s", 900))

    def _validated(self, body: dict) -> dict:
        new = dict(self.settings)
        if "room_url" in body:
            new["room_url"] = str(body["room_url"]).strip()
        if "record" in body:
            new["record"] = bool(body["record"])
        for f in _FIELDS:
            if f in body and body[f] not in (None, ""):
                new[f] = int(body[f]) if f == "max_sessions" else parse_duration(body[f])
        for agent in ("agent_a", "agent_b"):
            if isinstance(body.get(agent), dict):
                persona = dict(body[agent])
                name = str(persona.get("name", "")).strip()
                description = str(persona.get("description", "")).strip()
                gender = str(persona.get("gender", "")).strip()
                voice = str(persona.get("voice", "")).strip()
                tone = str(persona.get("tone", "")).strip()
                if not name:
                    raise ValueError(f"Enter a name for {agent.replace('_', ' ').title()}")
                if not description:
                    raise ValueError(f"Enter a description for {agent.replace('_', ' ').title()}")
                if gender not in _GENDER_OPTIONS:
                    raise ValueError(f"Choose a valid gender for {agent.replace('_', ' ').title()}")
                if voice not in _VOICE_OPTIONS:
                    raise ValueError(f"Choose a valid voice tone for {agent.replace('_', ' ').title()}")
                if gender == "Male" and voice not in _MALE_VOICE_OPTIONS:
                    raise ValueError(f"Choose a masculine voice tone for {agent.replace('_', ' ').title()}")
                if gender == "Female" and voice not in _FEMALE_VOICE_OPTIONS:
                    raise ValueError(f"Choose a feminine voice tone for {agent.replace('_', ' ').title()}")
                if tone not in _TONE_OPTIONS:
                    raise ValueError(f"Choose a valid speaking tone for {agent.replace('_', ' ').title()}")
                new[agent] = {"name": name, "gender": gender, "voice": voice, "tone": tone, "description": description}
        if not new["room_url"].startswith(("http://", "https://")):
            raise ValueError("Enter the Zencastr room URL (https://...)")
        if not (self.base_cfg.get("api_keys") or any(self.base_cfg["secrets"].values())):
            raise ValueError("No Gemini API keys in .env (GEMINI_API_KEYS=... or GEMINI_API_KEY_1=...)")
        Plan.from_config(new).validate()
        if new["max_session_s"] < new["min_session_s"]:
            raise ValueError("maximum session duration must be >= minimum")
        if new["gap_max_s"] < new["gap_min_s"]:
            raise ValueError("maximum gap must be >= minimum gap")
        return new

    # ------------------------------------------------------------ state
    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def snapshot(self) -> dict:
        if self.orch is not None:
            snap = self.orch.snapshot()
        elif self._last_snapshot is not None:
            snap = {**self._last_snapshot, "session_running": False, "recording": False, "active_speaker": None}
        else:
            plan = Plan.from_config(self.settings)
            est = plan.estimate_sessions()
            snap = {"phase": "idle · press Start", "session_running": False, "session_elapsed_s": 0,
                    "min_duration_s": plan.min_session_s, "session_length_s": 0, "sessions_completed": 0,
                    "target_sessions": est if est is not None else "∞", "run_elapsed_s": 0,
                    "total_duration_s": plan.total_duration_s, "gap_left_s": 0, "recording": False, "topic": "",
                    "personas": [], "active_speaker": None, "silence_s": 0, "silence_state": "active",
                    "silence_step_s": self.base_cfg["silence"]["step_s"], "bye_nudges": 0, "connections": [],
                    "keys": self._keys_view.summary(), "transcript": []}
        snap["controls"] = {
            "enabled": True,
            "running": self.running,
            "stopping": bool(self.orch and self.orch.stopping),
            "settings": self.settings,
            "login_open": [a for a, p in self._logins.items() if p.context is not None],
            "last_error": self.last_error,
            "key_count": len(self._keys_view),
        }
        return snap

    # ------------------------------------------------------------ actions
    async def start(self, body: dict) -> dict:
        if self.running:
            raise ValueError("A run is already in progress")
        self.settings = self._validated(body)
        self.settings_file.write_text(json.dumps(self.settings, indent=1), encoding="utf-8")
        await self.close_logins()       # the run needs the Chrome profiles
        cfg = copy.deepcopy(self.base_cfg)
        cfg["room_url"] = self.settings["room_url"]
        cfg["session"].update({f: self.settings[f] for f in _FIELDS})
        cfg["session"]["random_personas"] = False
        for agent in ("agent_a", "agent_b"):
            cfg["agents"][agent].update({
                "name": self.settings[agent]["name"],
                "gender": self.settings[agent]["gender"],
                "voice": self.settings[agent]["voice"],
                "tone": self.settings[agent]["tone"],
                "description": self.settings[agent]["description"],
            })
        from .orchestrator import Orchestrator   # imported lazily: keeps UI start-up light
        self.last_error = ""
        self._last_snapshot = None
        self.orch = Orchestrator(cfg, record=self.settings["record"], dashboard=self.dashboard)
        self.task = asyncio.create_task(self._run(self.orch), name="run")
        log.info("Run started from the dashboard")
        return {"ok": True}

    async def _run(self, orch) -> None:
        try:
            await orch.run()
        except Exception as exc:
            log.exception("Run failed")
            self.last_error = f"{type(exc).__name__}: {exc}"
        finally:
            self._last_snapshot = orch.snapshot()
            if self.last_error:
                self._last_snapshot["phase"] = "error"
            self.orch = None
            self._keys_view = self._make_keypool()

    async def stop(self) -> dict:
        if not self.running or self.orch is None:
            raise ValueError("Nothing is running")
        self.orch.request_stop()
        return {"ok": True}

    async def login(self, agent: str) -> dict:
        if agent not in ("agent_a", "agent_b"):
            raise ValueError("unknown profile")
        if self.running:
            raise ValueError("Stop the run before opening a login window (the profile is in use)")
        prof = self._logins.get(agent)
        if prof is not None and prof.context is not None:
            await prof.page.bring_to_front()
            return {"ok": True}
        from playwright.async_api import async_playwright
        from .browser import Profile
        if self._pw is None:
            self._pw_cm = async_playwright()
            self._pw = await self._pw_cm.__aenter__()
        prof = Profile(agent, self.base_cfg, 0 if agent == "agent_a" else 1, None, is_host=agent == "agent_a")
        await prof.launch(self._pw, inject=False)
        prof.context.on("close", lambda _ctx: setattr(prof, "context", None))
        self._logins[agent] = prof
        try:
            await prof.page.goto(self.base_cfg["browser"]["setup_url"], wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            log.warning("Login page didn't finish loading (continue in the window): %s", exc)
        return {"ok": True}

    async def close_logins(self) -> dict:
        for prof in list(self._logins.values()):
            await prof.close()
        self._logins.clear()
        return {"ok": True}

    # ------------------------------------------------------------ lifetime
    async def serve_forever(self, open_browser: bool = True) -> None:
        port = self.base_cfg["ports"]["dashboard"]
        server, task = await serve(self.dashboard.app, port, "dashboard")
        url = f"http://localhost:{port}"
        log.info("UI ready: %s  (Ctrl+C to quit)", url)
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        try:
            await task
        finally:
            if self.running and self.orch is not None:
                self.orch.request_stop()
                try:
                    await self.task
                except BaseException:
                    pass
            await self.close_logins()
            if self._pw_cm is not None:
                try:
                    await self._pw_cm.__aexit__(None, None, None)
                except Exception:
                    pass
            server.should_exit = True
