"""Wires browsers, audio bridge, Gemini agents, silence recovery, recording and dashboard."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from pathlib import Path

from . import personas
from .bridge import Bridge
from .browser import BrowserManager, Profile
from .config import ROOT
from .dashboard import Dashboard, serve
from .gemini_agent import GeminiAgent
from .keys import KeyPool, label
from .planner import Plan
from .silence import SilenceMonitor, SilenceState

log = logging.getLogger("orchestrator")
AGENTS = ("agent_a", "agent_b")


class Orchestrator:
    def __init__(self, cfg: dict, *, record: bool = True, muted: bool = False, dashboard: Dashboard | None = None):
        self.cfg = cfg
        self.record = record
        s = cfg["session"]
        names = {a: cfg["agents"][a]["name"] for a in AGENTS}
        self.names = names
        self.agents = {
            a: GeminiAgent(a, names[a], names[o], cfg["secrets"][a], cfg["agents"][a]["voice"], cfg,
                           on_audio=self._on_agent_audio, on_interrupted=self._on_interrupted,
                           on_transcript=self._on_transcript, on_rate_limit=self._on_rate_limit)
            for a, o in (("agent_a", "agent_b"), ("agent_b", "agent_a"))
        }
        self.bridge = Bridge(list(AGENTS), on_pcm=self._on_call_audio)
        self._own_dashboard = dashboard is None
        self.dashboard = dashboard or Dashboard(self.snapshot, muted=muted)
        self.browsers = BrowserManager(cfg, self.bridge)
        self.browsers.on_rejoined = self._on_rejoined
        self.silence = SilenceMonitor(cfg["silence"]["step_s"])

        self.plan = Plan.from_config(s)
        self.plan.validate()
        self.topics = personas.topic_pool(s.get("topics"), s.get("use_builtin_topics", True))
        kcfg = cfg.get("keys", {})
        pool_keys = cfg.get("api_keys") or [k for k in cfg["secrets"].values() if k]
        state = kcfg.get("state_file")
        self.keypool = KeyPool(pool_keys, ROOT / state if state else None, kcfg.get("cooldown_s", 900))

        self.phase = "starting"
        self.topic = ""
        self.session_running = False
        self.session_started = 0.0
        self.session_elapsed = 0.0
        self.session_length = 0.0
        self.sessions_completed = 0
        self.recording = False
        self.last_speaker: str | None = None
        self.transcript: deque = deque(maxlen=14)
        self.persona_info: dict[str, dict] = {}
        self.run_started = 0.0
        self.gap_until = 0.0
        self.keys_exhausted = False
        self.bye_nudges = 0
        self.stopping = False
        self.stop_event = asyncio.Event()
        self._wrapping = False
        self._limited: dict[str, str] = {}
        self._last_bye_nudge = 0.0
        self._names_confirmed = False
        self._overheads: list[float] = []
        self._servers: list = []

    # ------------------------------------------------------------ callbacks
    def _on_call_audio(self, agent: str, pcm16k: bytes) -> None:
        # Audio this agent HEARS in the call (i.e. the other agent) -> its Gemini session.
        self.agents[agent].send_audio(pcm16k)

    def _on_agent_audio(self, agent: str, pcm24k: bytes) -> None:
        # Audio this agent SAYS -> its virtual mic in Chrome + dashboard monitor.
        self.bridge.send_pcm(agent, pcm24k)
        self.dashboard.push_audio(agent, pcm24k)

    def _on_interrupted(self, agent: str) -> None:
        self.bridge.clear(agent)

    def _on_transcript(self, agent: str, text: str) -> None:
        self.transcript.append({"who": self.names[agent], "text": text})
        # Early-goodbye guard: if someone says bye before the wrap-up, the friend pulls them back.
        now = time.monotonic()
        if (self.session_running and not self._wrapping and personas.is_goodbye(text)
                and now - self._last_bye_nudge > 15):
            self._last_bye_nudge = now
            self.bye_nudges += 1
            other = self._other(agent)
            log.info("%s said bye too early -> %s keeps the conversation going", self.names[agent], self.names[other])
            self.agents[other].send_text(personas.keep_going(self.names[agent], self.topic))
            self.agents[agent].send_text(personas.no_bye_reminder(), turn_complete=False)

    def _on_rate_limit(self, agent: str, error: str) -> None:
        key = self.agents[agent].api_key
        log.error("%s: API key %s hit its free-tier limit", self.names[agent], label(key))
        self.keypool.mark_exhausted(key, error)
        self._limited[agent] = error

    async def _on_rejoined(self, profile: Profile) -> None:
        self._names_confirmed = False
        if profile.is_host and self.session_running and self.record and self.recording:
            if await profile._first_visible(self.cfg["zencastr"]["recording_active"]) is None:
                log.warning("Host rejoined mid-session and recording is not active -> restarting recording")
                self.recording = await profile.start_recording()

    # ------------------------------------------------------------ control
    def request_stop(self) -> None:
        """Graceful stop: end the conversation, stop recording, wait for upload, leave, close."""
        if not self.stopping:
            log.warning("Stop requested -> finishing gracefully")
        self.stopping = True
        self.stop_event.set()

    async def _wait(self, seconds: float) -> bool:
        """Sleep, but wake up early on Stop. Returns True if Stop was requested."""
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=max(0.0, seconds))
        except asyncio.TimeoutError:
            pass
        return self.stop_event.is_set()

    # ------------------------------------------------------------ state
    def last_speech(self) -> float:
        return max(a.last_speech for a in self.agents.values())

    def active_speaker(self) -> str | None:
        now = time.monotonic()
        speaking = [a for a in AGENTS if self.agents[a].is_speaking(now)]
        return " + ".join(self.names[a] for a in speaking) or None

    def run_elapsed(self) -> float:
        return time.monotonic() - self.run_started if self.run_started else 0.0

    def snapshot(self) -> dict:
        now = time.monotonic()
        if self.session_running:
            self.session_elapsed = now - self.session_started
        conns = []
        for p in self.browsers.profiles:
            ch = self.bridge.channels[p.agent]
            if not p.page_alive():
                status = "closed"
            elif p.lock.locked() and not p.joined:
                status = "joining"
            elif p.joined:
                status = f"in room · rtc {ch.rtc_state()}" + ("" if ch.connected else " · bridge lost")
            else:
                status = "not joined"
            if p.rejoins:
                status += f" · rejoins {p.rejoins}"
            conns.append({"label": f"Profile {p.agent[-1].upper()} ({p.name}) · Zencastr", "status": status})
        for a in AGENTS:
            g = self.agents[a]
            status = g.status + (f" · 429s {g.rate_limit_hits}" if g.rate_limit_hits else "")
            conns.append({"label": f"Gemini Live · {g.name} · key {label(g.api_key)}", "status": status})
        est = self.plan.estimate_sessions()
        return {
            "phase": self.phase,
            "session_running": self.session_running,
            "session_elapsed_s": round(self.session_elapsed, 1),
            "min_duration_s": self.plan.min_session_s,
            "session_length_s": round(self.session_length, 1),
            "sessions_completed": self.sessions_completed,
            "target_sessions": est if est is not None else "∞",
            "run_elapsed_s": round(self.run_elapsed(), 1),
            "total_duration_s": self.plan.total_duration_s,
            "gap_left_s": round(max(0.0, self.gap_until - now), 1),
            "recording": self.recording,
            "topic": self.topic,
            "personas": [{"agent": a, **self.persona_info.get(a, {"name": self.names[a], "role": ""})} for a in AGENTS],
            "active_speaker": self.active_speaker(),
            "silence_s": round(self.silence.silence_s(self.last_speech(), now), 1) if self.session_running else 0.0,
            "silence_state": self.silence.state.value,
            "silence_step_s": self.silence.step_s,
            "bye_nudges": self.bye_nudges,
            "connections": conns,
            "keys": self.keypool.summary(),
            "transcript": list(self.transcript),
        }

    # ------------------------------------------------------------ servers
    async def start_servers(self) -> None:
        self._servers.append(await serve(self.bridge.app, self.cfg["ports"]["bridge"], "audio bridge"))
        if self._own_dashboard:
            self._servers.append(await serve(self.dashboard.app, self.cfg["ports"]["dashboard"], "dashboard"))
            log.info("Dashboard: http://localhost:%d", self.cfg["ports"]["dashboard"])

    async def stop_servers(self) -> None:
        for server, task in self._servers:
            server.should_exit = True
        for _, task in self._servers:
            try:
                await asyncio.wait_for(task, 5)
            except Exception:
                pass
        self._servers.clear()

    # ------------------------------------------------------------ main flow
    async def run(self) -> None:
        await self.start_servers()
        try:
            self.phase = "launching Chrome"
            await self.browsers.start()
            self.phase = "joining Zencastr"
            await self.browsers.join_both()
            for p in self.browsers.profiles:
                if not await self.bridge.wait_connected(p.agent, 20):
                    log.error("%s: audio bridge never connected (check the page console for [TA] logs)", p.name)
            self.browsers.start_watchdog()
            self.run_started = time.monotonic()
            est = self.plan.estimate_sessions()
            log.info("Plan: sessions %.0f-%.0f s, total %s, gaps %.0f-%.0f s -> about %s sessions",
                     self.plan.min_session_s, self.plan.max_session_s,
                     f"{self.plan.total_duration_s:.0f} s" if self.plan.total_duration_s else "until Stop",
                     self.plan.gap_min_s, self.plan.gap_max_s, est if est is not None else "unlimited")
            while not self.stop_event.is_set():
                self._update_overhead_estimate()
                length = self.plan.next_session_length(self.run_elapsed(), self.sessions_completed)
                if length is None:
                    break
                if not self.keypool.available():
                    self.keys_exhausted = True
                    log.error("All %d API keys have hit their free-tier limits; ending the run.", len(self.keypool))
                    break
                t0 = time.monotonic()
                await self.run_session(self.sessions_completed + 1, length)
                self._overheads.append(max(0.0, time.monotonic() - t0 - self.session_elapsed))
                if self.stop_event.is_set() or self.keys_exhausted:
                    break
                gap = self.plan.next_gap(self.run_elapsed(), self.sessions_completed)
                if gap is None:
                    break
                if gap > 0:
                    self.phase = f"idle gap ({gap:.0f}s)"
                    log.info("Idle gap of %.0fs before the next session", gap)
                    self.gap_until = time.monotonic() + gap
                    await self._wait(gap)
                    self.gap_until = 0.0
            if self.keys_exhausted:
                self._final_phase = "done · all API keys exhausted"
            elif self.stop_event.is_set():
                self._final_phase = "stopped by user"
            else:
                self._final_phase = "done"
            log.info("Run finished: %d sessions completed.", self.sessions_completed)
        finally:
            await self.shutdown()

    def _update_overhead_estimate(self) -> None:
        if self._overheads:
            self.plan.overhead_s = max(30.0, sum(self._overheads[-3:]) / len(self._overheads[-3:]))

    def _assign_personas(self, length_s: float) -> None:
        s = self.cfg["session"]
        if s.get("random_personas", True):
            pa, pb, rel = personas.pick_pair(voices=s.get("voices"))
        else:
            pa, pb = ({"name": self.cfg["agents"][a]["name"], "voice": self.cfg["agents"][a]["voice"], "role": "",
                       "tone": self.cfg["agents"][a].get("tone", ""),
                       "gender": self.cfg["agents"][a].get("gender", ""),
                       "desc": self.cfg["agents"][a].get("description",
                                                         personas.PERSONAS.get(self.cfg["agents"][a]["name"],
                                                                               "a friendly person."))}
                      for a in AGENTS)
            rel = "close friends"
        for a, me, friend in (("agent_a", pa, pb), ("agent_b", pb, pa)):
            g = self.agents[a]
            g.name, g.friend, g.voice = me["name"], friend["name"], me["voice"]
            g.system_instruction = personas.session_prompt(me, friend, self.topic, rel, length_s / 60)
            self.names[a] = me["name"]
            self.persona_info[a] = {"name": me["name"], "role": me.get("role", ""), "voice": me["voice"]}
        log.info("Personas: %s (%s, %s) & %s (%s, %s) · %s", pa["name"], pa.get("role", ""), pa["voice"],
                 pb["name"], pb.get("role", ""), pb["voice"], rel)

    # ------------------------------------------------------------ presence gate
    def _basic_presence(self) -> bool:
        """Both pages joined, WebRTC connected, and each side receives the other's audio track."""
        for p in self.browsers.profiles:
            ch = self.bridge.channels[p.agent]
            if not (p.joined and p.page_alive() and not p.lock.locked() and ch.connected
                    and ch.remote_tracks > 0 and ch.rtc_state() == "connected"):
                return False
        return True

    async def _names_visible(self) -> bool:
        """Each window shows the OTHER participant's display name (they are really in the studio)."""
        dn = self.cfg["browser"]["display_names"]
        for p, other in ((self.browsers.a, "agent_b"), (self.browsers.b, "agent_a")):
            name = dn.get(other, "")
            if not name:
                continue
            try:
                if not await p.page.get_by_text(name, exact=False).first.is_visible():
                    return False
            except Exception:
                return False
        return True

    async def wait_both_present(self) -> bool:
        """Block until both participants have been in the call for record_delay_after_join_s.
        Returns False if Stop was requested meanwhile."""
        s = self.cfg["session"]
        delay = float(s.get("record_delay_after_join_s", 10))
        fallback = float(s.get("presence_name_fallback_s", 60))
        since = basic_since = None
        last_log = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            basic = self._basic_presence()
            basic_since = (basic_since or now) if basic else None
            if basic and not self._names_confirmed:
                if await self._names_visible():
                    self._names_confirmed = True
                elif now - basic_since >= fallback:
                    log.warning("Participant names not found on screen; trusting WebRTC presence "
                                "(both sides receive each other's audio).")
                    self._names_confirmed = True
            present = basic and self._names_confirmed
            since = (since or now) if present else None
            if present and now - since >= delay:
                return True
            if now - last_log > 15:
                last_log = now
                if present:
                    log.info("Both participants in the call; recording starts in %.0fs", delay - (now - since))
                else:
                    log.info("Waiting for both participants to be in the call before recording...")
            if await self._wait(0.5):
                break
        return False

    # ------------------------------------------------------------ one session
    async def run_session(self, number: int, length_s: float | None = None) -> None:
        s = self.cfg["session"]
        length_s = length_s or self.plan.min_session_s
        self.session_length = length_s
        self.session_elapsed = 0.0
        self.topic = personas.pick_topic(self.topics)
        self._assign_personas(length_s)
        log.info("=== Session %d · %.1f min · topic: %s ===", number, length_s / 60, self.topic)

        self.phase = f"session {number}: waiting for both participants"
        if not await self.wait_both_present():
            return

        keys = self.keypool.take(2)
        if not keys:
            self.keys_exhausted = True
            return
        self._limited.clear()
        self.phase = f"session {number}: connecting agents"
        for a, key in zip(AGENTS, keys):
            self.agents[a].set_api_key(key)
            self.agents[a].start(self.topic, fresh=True)
        if not await self._connect_with_key_rotation(timeout=90):
            for a in AGENTS:
                await self.agents[a].stop()
            return
        self.keypool.mark_session([self.agents[a].api_key for a in AGENTS])

        if self.record:
            self.phase = f"session {number}: starting recording"
            if not self._basic_presence():   # someone dropped while agents connected
                if not await self.wait_both_present():
                    for a in AGENTS:
                        await self.agents[a].stop()
                    return
            self.recording = await self.browsers.a.start_recording()

        self.session_started = time.monotonic()
        self.session_running = True
        self._wrapping = False
        self.silence.reset(time.monotonic())
        self.last_speaker = None
        self.phase = f"session {number}: live"
        self.agents["agent_a"].send_text(personas.kickoff(self.names["agent_b"], self.topic))

        ended_by_limit = False
        next_switch_s = 15 * 60
        try:
            while time.monotonic() - self.session_started < length_s:
                if await self._wait(0.25):
                    break
                if self._limited:
                    ended_by_limit = True
                    log.error("API key exhausted during the session (%s) -> ending this session early; "
                              "the next session uses another key", ", ".join(self.names[a] for a in self._limited))
                    break
                self._tick()
                elapsed = time.monotonic() - self.session_started
                if elapsed >= next_switch_s and length_s - elapsed > 60:
                    next_switch_s += 15 * 60
                    self.topic = personas.pick_topic(self.topics, exclude=self.topic)
                    log.info("15 min passed -> new topic: %s", self.topic)
                    self.agents[self._next_target()].send_text(personas.switch_topic(self.topic), turn_complete=False)
                    
            if not ended_by_limit and not self.stop_event.is_set():
                # Wrap up: ask the agent who did NOT speak last to say goodbye, then let it finish.
                self.phase = f"session {number}: wrapping up"
                self._wrapping = True
                closer = self._next_target()
                self.agents[closer].send_text(personas.wrap_up(self.names[self._other(closer)]))
                end = time.monotonic() + s["wrap_up_s"]
                await self._wait(3)
                while time.monotonic() < end and not self.stop_event.is_set():
                    if self.silence.silence_s(self.last_speech(), time.monotonic()) > 2.5:
                        break
                    await self._wait(0.25)
        finally:
            self.session_running = False
            self._wrapping = False
            self.session_elapsed = time.monotonic() - self.session_started
            for a in AGENTS:
                await self.agents[a].stop()
                self.bridge.clear(a)
            if self.record and self.recording:
                self.phase = f"session {number}: stopping recording"
                if await self.browsers.a.stop_recording():
                    self.recording = False
                    self.phase = f"session {number}: waiting for upload"
                    await self.browsers.a.wait_upload()
        self.sessions_completed += 1
        log.info("=== Session %d done (%.0fs%s) · %d completed ===", number, self.session_elapsed,
                 ", ended early: key limit" if ended_by_limit else "", self.sessions_completed)

    async def _connect_with_key_rotation(self, timeout: float) -> bool:
        """Wait for both Gemini sessions; swap in a fresh key for any agent that hits a quota error."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.stop_event.is_set():
                return False
            for a in list(self._limited):
                self._limited.pop(a)
                in_use = tuple(self.agents[x].api_key for x in AGENTS)
                new = self.keypool.take(1, exclude=in_use)
                if not new:
                    log.error("No API key left for %s; ending the run.", self.names[a])
                    self.keys_exhausted = True
                    return False
                log.info("%s: switching to API key %s", self.names[a], label(new[0]))
                await self.agents[a].stop()
                self.agents[a].set_api_key(new[0])
                self.agents[a].start(self.topic, fresh=True)
            if all(g.connected for g in self.agents.values()):
                return True
            await asyncio.sleep(0.25)
        log.warning("Not all Gemini sessions are connected yet; starting anyway (they keep retrying)")
        return True

    @staticmethod
    def _other(agent: str) -> str:
        return "agent_b" if agent == "agent_a" else "agent_a"

    def _next_target(self) -> str:
        """The agent expected to talk next: whoever did not speak last."""
        return self._other(self.last_speaker) if self.last_speaker else "agent_a"

    def _tick(self) -> None:
        now = time.monotonic()
        for a in AGENTS:
            if self.agents[a].is_speaking(now):
                self.last_speaker = a
        action = self.silence.update(self.last_speech(), now)
        if action is None:
            return
        target = self._next_target()
        agent, friend = self.agents[target], self.names[self._other(target)]
        if action is SilenceState.FOLLOW_UP:
            log.info("Silence %.0fs -> %s asks a follow-up", self.silence.step_s, agent.name)
            agent.send_text(personas.follow_up(friend))
        elif action is SilenceState.SWITCH_TOPIC:
            self.topic = personas.pick_topic(self.topics, exclude=self.topic)
            log.info("Silence %.0fs -> %s switches topic to %s", 2 * self.silence.step_s, agent.name, self.topic)
            agent.send_text(personas.switch_topic(self.topic))
        elif action is SilenceState.RECONNECT:
            log.warning("Silence %.0fs -> reconnecting %s's Gemini session", 3 * self.silence.step_s, agent.name)
            agent.request_reconnect()
            agent.send_text(personas.follow_up(friend))   # delivered once the session is back

    async def shutdown(self) -> None:
        self.phase = "shutting down" if not self.stopping else "stopping: closing everything"
        self.session_running = False
        for a in self.agents.values():
            try:
                await a.stop()
            except Exception:
                pass
        try:
            if self.recording and self.browsers.a.page_alive():
                self.phase = "stopping: stopping recording"
                if await self.browsers.a.stop_recording():
                    self.recording = False
                    self.phase = "stopping: waiting for upload"
                    await self.browsers.a.wait_upload()
            for p in self.browsers.profiles:
                if p.page_alive():
                    await p.leave()
        except Exception as exc:
            log.error("Error while leaving the call: %s", exc)
        await self.browsers.stop()
        await self.stop_servers()
        self.phase = getattr(self, "_final_phase", "") or "stopped"
        log.info("Shut down cleanly.")
