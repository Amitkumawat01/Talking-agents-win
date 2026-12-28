"""One Gemini Live API voice agent (google-genai SDK), with reconnect + backoff.

Audio in : 16 kHz 16-bit PCM (the other agent's voice, captured from the call)
Audio out: 24 kHz 16-bit PCM (sent to this agent's virtual mic in Chrome)
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from google import genai
from google.genai import types

from .audio import GEMINI_IN_RATE, GEMINI_OUT_RATE, duration_s, rms
from .backoff import Backoff, is_rate_limit
from .personas import system_prompt

log = logging.getLogger("gemini")
AUDIO_MIME = f"audio/pcm;rate={GEMINI_IN_RATE}"


class GeminiAgent:
    def __init__(self, agent_id: str, name: str, friend: str, api_key: str, voice: str, cfg: dict,
                 on_audio: Callable[[str, bytes], None] | None = None,
                 on_interrupted: Callable[[str], None] | None = None,
                 on_transcript: Callable[[str, str], None] | None = None,
                 on_rate_limit: Callable[[str, str], None] | None = None):
        self.agent_id, self.name, self.friend, self.voice = agent_id, name, friend, voice
        self.g = cfg["gemini"]
        self.energy_threshold = cfg["silence"]["energy_threshold"]
        self.api_key = api_key
        self.client = genai.Client(api_key=api_key, http_options={"api_version": self.g.get("api_version", "v1beta")})
        self.on_rate_limit = on_rate_limit
        self.system_instruction: str | None = None   # per-session override of the persona prompt
        self.on_audio, self.on_interrupted, self.on_transcript = on_audio, on_interrupted, on_transcript

        self.topic = "food"
        self.status = "idle"            # idle | connecting | connected | backoff | stopped | error
        self.last_error = ""
        self.rate_limit_hits = 0
        self.reconnects = 0
        self.speaking_until = 0.0       # monotonic time this agent's queued audio finishes playing
        self.last_speech = 0.0          # monotonic time of the last audible output chunk (end time)
        self._handle: str | None = None
        self._in_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=60)   # ~6 s of 100 ms chunks
        self._text_q: asyncio.Queue[str] = asyncio.Queue()
        self._reconnect = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._transcript_buf = ""

    # ------------------------------------------------------------ public API
    @property
    def connected(self) -> bool:
        return self.status == "connected"

    def is_speaking(self, now: float | None = None) -> bool:
        return (now or time.monotonic()) < self.speaking_until

    def start(self, topic: str, fresh: bool = True) -> None:
        """(Re)start the session loop. fresh=True drops resumption state (new conversation)."""
        self.topic = topic
        if fresh:
            self._handle = None
            self._drain()
        self._stop.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"gemini-{self.agent_id}")
        else:
            self._reconnect.set()

    async def stop(self) -> None:
        self._stop.set()
        self._reconnect.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
        self._task = None
        self.status = "stopped"
        self._drain()

    def request_reconnect(self) -> None:
        log.info("%s: reconnect requested", self.name)
        self._reconnect.set()

    def send_audio(self, pcm16k: bytes) -> None:
        """Feed call audio (16 kHz). Non-blocking; drops oldest audio if the link is slow."""
        if self.status != "connected":
            return
        if self.g.get("half_duplex", True) and time.monotonic() < self.speaking_until + self.g.get("half_duplex_tail_s", 0.4):
            pcm16k = bytes(len(pcm16k))   # we are talking: send silence (keeps the session alive, no echo)
        if self._in_q.full():
            try:
                self._in_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._in_q.put_nowait(pcm16k)

    def send_text(self, text: str, turn_complete: bool = True) -> None:
        """Queue a director note / text turn; delivered as soon as the session is up.
        turn_complete=False adds it as context only (the model does not reply to it)."""
        self._text_q.put_nowait(text if turn_complete else (text, False))

    def set_api_key(self, api_key: str) -> None:
        """Use another API key from the next (re)connect on."""
        if api_key != self.api_key:
            self.api_key = api_key
            self.client = genai.Client(api_key=api_key,
                                       http_options={"api_version": self.g.get("api_version", "v1beta")})

    # ------------------------------------------------------------ internals
    def _drain(self) -> None:
        for q in (self._in_q, self._text_q):
            while not q.empty():
                q.get_nowait()

    def _config(self) -> types.LiveConnectConfig:
        speech = {"voice_config": {"prebuilt_voice_config": {"voice_name": self.voice}}}
        if self.g.get("language_code"):
            speech["language_code"] = self.g["language_code"]
        kwargs = dict(
            response_modalities=["AUDIO"],
            system_instruction=self.system_instruction or system_prompt(self.name, self.friend, self.topic),
            speech_config=speech,
            output_audio_transcription={},
            session_resumption=types.SessionResumptionConfig(handle=self._handle),
        )
        if self.g.get("context_compression", True):
            kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow())
        return types.LiveConnectConfig(**kwargs)

    async def _run(self) -> None:
        backoff = Backoff(self.g.get("backoff_base_s", 2), self.g.get("backoff_max_s", 120))
        failures = 0
        while not self._stop.is_set():
            self._reconnect.clear()
            self.status = "connecting"
            try:
                async with self.client.aio.live.connect(model=self.g["model"], config=self._config()) as session:
                    self.status = "connected"
                    backoff.reset()
                    failures = 0
                    log.info("%s: Gemini Live connected (%s, voice %s, resumed=%s)",
                             self.name, self.g["model"], self.voice, bool(self._handle))
                    await self._session_loop(session)
                if not self._stop.is_set():
                    self.reconnects += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                limited = is_rate_limit(exc)
                self.last_error = f"{type(exc).__name__}: {exc}"[:300]
                if limited:
                    self.rate_limit_hits += 1
                    if self.on_rate_limit:
                        self.on_rate_limit(self.agent_id, self.last_error)
                    log.error("%s: RATE LIMIT / QUOTA (429 RESOURCE_EXHAUSTED) on free tier: %s",
                              self.name, self.last_error)
                else:
                    log.error("%s: Gemini session error: %s", self.name, self.last_error)
                if "resum" in str(exc).lower() or "handle" in str(exc).lower():
                    self._handle = None    # stale resumption handle: start clean
                if failures >= self.g.get("max_connect_attempts", 8) and not limited:
                    log.error("%s: %d failed attempts in a row; still retrying with max backoff", self.name, failures)
                delay = backoff.next_delay(rate_limited=limited)
                self.status = "backoff"
                log.warning("%s: retrying in %.1fs", self.name, delay)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
        self.status = "stopped"

    async def _session_loop(self, session) -> None:
        tasks = [asyncio.create_task(self._sender(session)),
                 asyncio.create_task(self._text_sender(session)),
                 asyncio.create_task(self._receiver(session))]
        waiter = asyncio.create_task(self._reconnect.wait())
        try:
            done, _ = await asyncio.wait(tasks + [waiter], return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not waiter and t.exception():
                    raise t.exception()
        finally:
            for t in tasks + [waiter]:
                t.cancel()
            await asyncio.gather(*tasks, waiter, return_exceptions=True)
            self.speaking_until = min(self.speaking_until, time.monotonic())

    async def _sender(self, session) -> None:
        while True:
            chunk = await self._in_q.get()
            await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type=AUDIO_MIME))

    async def _text_sender(self, session) -> None:
        while True:
            item = await self._text_q.get()
            text, complete = item if isinstance(item, tuple) else (item, True)
            log.info("%s <- %s", self.name, text)
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=complete)

    async def _receiver(self, session) -> None:
        while True:
            got = 0
            async for msg in session.receive():
                got += 1
                if msg.session_resumption_update and msg.session_resumption_update.new_handle:
                    if msg.session_resumption_update.resumable:
                        self._handle = msg.session_resumption_update.new_handle
                if msg.go_away is not None:
                    log.info("%s: server GoAway (time left %s) -> reconnecting with resumption",
                             self.name, msg.go_away.time_left)
                    self._reconnect.set()
                sc = msg.server_content
                if not sc:
                    continue
                if sc.interrupted:
                    self.speaking_until = time.monotonic()
                    if self.on_interrupted:
                        self.on_interrupted(self.agent_id)
                if sc.model_turn:
                    for part in sc.model_turn.parts or []:
                        if part.inline_data and part.inline_data.data:
                            self._handle_audio(part.inline_data.data)
                if sc.output_transcription and sc.output_transcription.text:
                    self._transcript_buf += sc.output_transcription.text
                if sc.turn_complete and self._transcript_buf.strip():
                    log.info("%s: %s", self.name, self._transcript_buf.strip())
                    if self.on_transcript:
                        self.on_transcript(self.agent_id, self._transcript_buf.strip())
                    self._transcript_buf = ""
            if not got:
                raise ConnectionError("Live session closed by server")

    def _handle_audio(self, pcm: bytes) -> None:
        now = time.monotonic()
        start = max(now, self.speaking_until)
        self.speaking_until = start + duration_s(pcm, GEMINI_OUT_RATE)
        if rms(pcm) >= self.energy_threshold:
            self.last_speech = self.speaking_until
        if self.on_audio:
            self.on_audio(self.agent_id, pcm)
