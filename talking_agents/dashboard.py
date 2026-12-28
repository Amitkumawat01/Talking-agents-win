"""Local dashboard (FastAPI + plain HTML/JS): live status + muteable audio monitor."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Callable

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

log = logging.getLogger("dashboard")
STATIC = Path(__file__).parent / "static"
AGENT_TAG = {"agent_a": b"A", "agent_b": b"B"}


class Dashboard:
    def __init__(self, snapshot: Callable[[], dict], muted: bool = False, controls=None):
        self.snapshot = snapshot
        self.muted = muted
        self.controls = controls          # UI mode: object with start/stop/login/close_logins/get_settings
        self._audio_clients: set[asyncio.Queue] = set()
        self.app = self._build()

    def push_audio(self, agent: str, pcm24k: bytes) -> None:
        """Forward agent speech to listening dashboards (dropped when muted or nobody listens)."""
        if self.muted or not self._audio_clients:
            return
        frame = AGENT_TAG.get(agent, b"A") + pcm24k
        for q in list(self._audio_clients):
            if q.full():
                continue   # slow client: drop rather than buffer
            q.put_nowait(frame)

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.get("/", response_class=HTMLResponse)
        async def index() -> str:
            return (STATIC / "dashboard.html").read_text(encoding="utf-8")

        @app.get("/api/state")
        async def state() -> dict:
            return {**self.snapshot(), "muted": self.muted}

        @app.post("/api/mute")
        async def mute(body: dict) -> dict:
            self.muted = bool(body.get("muted", not self.muted))
            log.info("dashboard audio monitor %s", "muted" if self.muted else "unmuted")
            return {"muted": self.muted}

        async def control(call) -> JSONResponse:
            if self.controls is None:
                return JSONResponse({"error": "controls are only available in UI mode (python main.py ui)"}, 404)
            try:
                return JSONResponse(await call())
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)

        @app.get("/api/control/settings")
        async def get_settings() -> JSONResponse:
            return await control(lambda: _aval(self.controls.get_settings()))

        @app.post("/api/control/start")
        async def start(body: dict) -> JSONResponse:
            return await control(lambda: self.controls.start(body))

        @app.post("/api/control/stop")
        async def stop() -> JSONResponse:
            return await control(lambda: self.controls.stop())

        @app.post("/api/control/login/{agent}")
        async def login(agent: str) -> JSONResponse:
            return await control(lambda: self.controls.login(agent))

        @app.post("/api/control/close-logins")
        async def close_logins() -> JSONResponse:
            return await control(lambda: self.controls.close_logins())

        @app.websocket("/ws/state")
        async def ws_state(ws: WebSocket) -> None:
            await ws.accept()
            try:
                while True:
                    await ws.send_json({**self.snapshot(), "muted": self.muted})
                    await asyncio.sleep(0.5)
            except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                pass

        @app.websocket("/ws/audio")
        async def ws_audio(ws: WebSocket) -> None:
            await ws.accept()
            q: asyncio.Queue = asyncio.Queue(maxsize=400)
            self._audio_clients.add(q)
            try:
                while True:
                    await ws.send_bytes(await q.get())
            except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                pass
            finally:
                self._audio_clients.discard(q)

        return app


async def _aval(value):
    return value


class _Server(uvicorn.Server):
    """uvicorn server that leaves SIGINT/SIGTERM to the app (so Ctrl+C stops everything cleanly)."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve(app: FastAPI, port: int, name: str) -> tuple[uvicorn.Server, asyncio.Task]:
    """Run a FastAPI app on 127.0.0.1:port inside the current event loop."""
    server = _Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           ws_max_size=4 * 1024 * 1024, lifespan="off"))
    task = asyncio.create_task(server.serve(), name=f"server-{name}")
    for _ in range(100):
        if server.started:
            break
        if task.done():
            try:
                task.result()
            except BaseException as exc:   # uvicorn exits via SystemExit on "address already in use"
                raise RuntimeError(f"{name}: cannot listen on 127.0.0.1:{port} (port in use?)") from exc
        await asyncio.sleep(0.05)
    log.info("%s listening on http://127.0.0.1:%d", name, port)
    return server, task
