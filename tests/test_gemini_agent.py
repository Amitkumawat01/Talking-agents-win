"""GeminiAgent against a fake Live session built from real google-genai types (no network)."""
import asyncio
import sys
from pathlib import Path

from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from talking_agents.audio import tone  # noqa: E402
from talking_agents.config import load_config  # noqa: E402
from talking_agents.gemini_agent import GeminiAgent  # noqa: E402


class FakeSession:
    def __init__(self):
        self.audio_in, self.text_in = [], []
        self._batches = asyncio.Queue()

    async def send_realtime_input(self, *, audio=None, **_):
        self.audio_in.append(audio.data)

    async def send_client_content(self, *, turns=None, turn_complete=True):
        self.text_in.append(turns.parts[0].text)
        pcm = tone(300, 0.5, 24000)
        await self._batches.put([
            types.LiveServerMessage(session_resumption_update=types.LiveServerSessionResumptionUpdate(
                new_handle="h1", resumable=True)),
            types.LiveServerMessage(server_content=types.LiveServerContent(
                model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(
                    data=pcm, mime_type="audio/pcm;rate=24000"))]),
                output_transcription=types.Transcription(text="arre yaar, "))),
            types.LiveServerMessage(server_content=types.LiveServerContent(
                output_transcription=types.Transcription(text="kya haal hai?"), turn_complete=True)),
        ])

    async def receive(self):
        for msg in await self._batches.get():
            yield msg


class FakeConnect:
    def __init__(self, owner):
        self.owner = owner

    async def __aenter__(self):
        self.owner.calls += 1
        if self.owner.calls == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")
        self.owner.session = FakeSession()
        return self.owner.session

    async def __aexit__(self, *a):
        return False


class FakeLive:
    def __init__(self):
        self.calls, self.session, self.configs = 0, None, []

    def connect(self, *, model, config):
        self.configs.append(config)
        return FakeConnect(self)


def test_agent_roundtrip_with_rate_limit_retry():
    async def scenario():
        cfg = load_config()
        cfg["gemini"]["backoff_base_s"] = 0.01
        audio, lines = [], []
        agent = GeminiAgent("agent_a", "Aarav", "Meera", "fake-key", "Puck", cfg,
                            on_audio=lambda a, p: audio.append(p), on_transcript=lambda a, t: lines.append(t))
        live = FakeLive()
        agent.client = type("C", (), {"aio": type("A", (), {"live": live})()})()
        agent.start("food")
        for _ in range(200):
            if agent.connected:
                break
            await asyncio.sleep(0.01)
        assert agent.connected and agent.rate_limit_hits == 1 and live.calls == 2
        agent.send_text("[DIRECTOR: start]")
        for _ in range(200):
            if lines:
                break
            await asyncio.sleep(0.01)
        agent.send_audio(b"\x00\x01" * 1600)   # arrives while Aarav is still talking
        await asyncio.sleep(0.05)
        assert lines == ["arre yaar, kya haal hai?"]
        assert audio and agent.is_speaking() and agent.last_speech > 0
        assert live.session.text_in == ["[DIRECTOR: start]"]
        assert live.session.audio_in and set(live.session.audio_in[0]) == {0}   # half-duplex: silence while speaking
        cfg_used = live.configs[-1]
        assert "Meera" in cfg_used.system_instruction and cfg_used.speech_config.voice_config.prebuilt_voice_config.voice_name == "Puck"
        agent.request_reconnect()                                              # resumes with the stored handle
        for _ in range(200):
            if live.calls == 3 and agent.connected:
                break
            await asyncio.sleep(0.01)
        assert live.configs[-1].session_resumption.handle == "h1"
        await agent.stop()
        assert agent.status == "stopped"

    asyncio.run(scenario())
