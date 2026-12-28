"""Local WebSocket audio bridge between Python and the injected page script.

  ws://127.0.0.1:<bridge_port>/ws/<agent_id>
    browser -> python : binary = 16 kHz int16 PCM captured from remote WebRTC tracks
                        text   = JSON events (hello, gum, pc, remote_track, stats)
    python  -> browser: binary = 24 kHz int16 PCM to play into the virtual mic
                        text   = JSON commands (clear)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

log = logging.getLogger("bridge")
STATIC = Path(__file__).parent / "static"

PcmCallback = Callable[[str, bytes], None]


@dataclass
class Channel:
    agent: str
    connected: bool = False
    connected_since: float = 0.0
    last_disconnect: float = 0.0
    last_message: float = 0.0
    url: str = ""
    gum_called: bool = False
    pcs: dict = field(default_factory=dict)        # id -> {"ice":..., "conn":...}
    remote_tracks: int = 0
    capture_rms: float = 0.0
    queued_s: float = 0.0
    out_q: asyncio.Queue | None = None
    conn_id: int = 0

    def rtc_state(self) -> str:
        """Best summary of all peer connections: connected > connecting > failed > none."""
        states = [p.get("conn") or p.get("ice") for p in self.pcs.values()]
        for s in ("connected", "completed", "connecting", "checking", "new", "disconnected", "failed"):
            if s in states:
                return "connected" if s == "completed" else s
        return "none"

    def has_failed_rtc(self) -> bool:
        live = [p for p in self.pcs.values() if p.get("conn") != "closed"]
        return bool(live) and all(p.get("ice") in ("failed", "disconnected") or p.get("conn") == "failed"
                                  for p in live)


class Bridge:
    def __init__(self, agents: list[str], on_pcm: PcmCallback | None = None):
        self.channels = {a: Channel(a) for a in agents}
        self.on_pcm = on_pcm
        self.on_event: Callable[[str, dict], None] | None = None
        self.app = self._build_app()

    # ------------------------------------------------------------- python API
    def send_pcm(self, agent: str, pcm: bytes) -> None:
        ch = self.channels[agent]
        if ch.connected and ch.out_q is not None:
            try:
                ch.out_q.put_nowait(pcm)
            except asyncio.QueueFull:
                log.warning("%s: outgoing audio queue full, dropping chunk", agent)

    def clear(self, agent: str) -> None:
        ch = self.channels[agent]
        if ch.connected and ch.out_q is not None:
            # Drop anything not yet sent, then tell the page to stop what is scheduled.
            while not ch.out_q.empty():
                ch.out_q.get_nowait()
            ch.out_q.put_nowait(json.dumps({"type": "clear"}))

    def reset_rtc(self, agent: str) -> None:
        ch = self.channels[agent]
        ch.pcs.clear()
        ch.remote_tracks = 0
        ch.gum_called = False

    async def wait_connected(self, agent: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.channels[agent].connected:
                return True
            await asyncio.sleep(0.2)
        return False

    # ------------------------------------------------------------- server
    def _build_app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/selftest", response_class=HTMLResponse)
        async def selftest() -> str:
            return (STATIC / "selftest.html").read_text(encoding="utf-8")

        @app.websocket("/ws/{agent}")
        async def ws_endpoint(ws: WebSocket, agent: str) -> None:
            if agent not in self.channels:
                await ws.close(code=4404)
                return
            await ws.accept()
            ch = self.channels[agent]
            ch.conn_id += 1
            my_id = ch.conn_id
            out_q: asyncio.Queue = asyncio.Queue(maxsize=2000)
            ch.out_q = out_q
            ch.connected, ch.connected_since = True, time.monotonic()
            log.info("%s: page bridge connected", agent)

            async def writer() -> None:
                while True:
                    item = await out_q.get()
                    if isinstance(item, (bytes, bytearray)):
                        await ws.send_bytes(item)
                    else:
                        await ws.send_text(item)

            wtask = asyncio.create_task(writer())
            try:
                while True:
                    msg = await ws.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    ch.last_message = time.monotonic()
                    if msg.get("bytes") is not None:
                        if self.on_pcm:
                            self.on_pcm(agent, msg["bytes"])
                    elif msg.get("text") is not None:
                        self._handle_event(ch, json.loads(msg["text"]))
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                wtask.cancel()
                if ch.conn_id == my_id:   # a page reload may already have opened a newer socket
                    ch.connected, ch.last_disconnect = False, time.monotonic()
                    ch.out_q = None
                log.info("%s: page bridge disconnected", agent)

        return app

    def _handle_event(self, ch: Channel, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "hello":
            ch.url = ev.get("url", "")
            ch.pcs.clear()          # new page load: old peer connections are gone
            ch.remote_tracks = 0
        elif kind == "gum":
            ch.gum_called = True
            log.info("%s: page requested media (audio=%s video=%s)", ch.agent, ev.get("audio"), ev.get("video"))
        elif kind == "pc":
            ch.pcs[ev["id"]] = {"ice": ev.get("ice"), "conn": ev.get("conn")}
            log.debug("%s: pc %s ice=%s conn=%s", ch.agent, ev["id"], ev.get("ice"), ev.get("conn"))
        elif kind in ("remote_track", "remote_track_ended"):
            ch.remote_tracks = ev.get("count", 0)
            log.info("%s: remote audio tracks = %s", ch.agent, ch.remote_tracks)
        elif kind == "stats":
            ch.capture_rms = float(ev.get("capture_rms", 0))
            ch.queued_s = float(ev.get("queued_s", 0))
            ch.remote_tracks = ev.get("remote_tracks", ch.remote_tracks)
        if self.on_event:
            self.on_event(ch.agent, ev)
