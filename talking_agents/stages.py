"""Stage-by-stage test commands (see README: "Build & verify in stages")."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path

from . import personas
from .audio import (GEMINI_IN_RATE, GEMINI_OUT_RATE, duration_s, resample, rms, tone, tone_ratio,
                    write_wav)
from .bridge import Bridge
from .browser import BrowserManager
from .config import ROOT
from .dashboard import serve
from .gemini_agent import GeminiAgent

log = logging.getLogger("stages")
OUT = ROOT / "out"
TONE_HZ = 440.0


async def _ainput(prompt: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(None, input, prompt)


# ---------------------------------------------------------------- Stage 1
async def setup(cfg: dict) -> None:
    """Open both persistent Chrome profiles side by side for a one-time manual Zencastr login."""
    bm = BrowserManager(cfg, bridge=None)
    await bm.start(inject=False)
    for p in bm.profiles:
        try:
            await p.page.goto(
                cfg["browser"]["setup_url"],
                wait_until="domcontentloaded",
                timeout=60_000,
            )
        except Exception as e:
            print(f"Page didn't finish loading, continue manually in the window: {e}")
    print("\nTwo Chrome windows are open:\n"
          "  left  = Profile A (Aarav) -> log in with the Zencastr HOST account (owner of the room)\n"
          "  right = Profile B (Meera) -> log in with a second Zencastr account (or stay a guest)\n"
          "Logins are saved in ./profiles/. Nothing is automated here.")
    await _ainput("Press Enter here when both are logged in... ")
    await bm.stop()
    print("Profiles saved. Next: python main.py join")


# ---------------------------------------------------------------- Stage 2
async def join(cfg: dict, hold_s: float) -> bool:
    bridge = Bridge(["agent_a", "agent_b"])
    servers = [await serve(bridge.app, cfg["ports"]["bridge"], "audio bridge")]
    bm = BrowserManager(cfg, bridge)
    ok = False
    try:
        await bm.start()
        ok = await bm.join_both()
        for p in bm.profiles:
            ch = bridge.channels[p.agent]
            await bridge.wait_connected(p.agent, 10)
            print(f"{p.name}: joined={p.joined} bridge={ch.connected} mic_taken={ch.gum_called} "
                  f"rtc={ch.rtc_state()} remote_audio_tracks={ch.remote_tracks}")
        print("PASS: both profiles joined" if ok else "CHECK: see messages above / screenshots in logs/")
        if hold_s:
            print(f"Holding the call for {hold_s:.0f}s (Ctrl+C to stop)...")
            await asyncio.sleep(hold_s)
        for p in bm.profiles:
            await p.leave()
    finally:
        await bm.stop()
        for s, _ in servers:
            s.should_exit = True
    return ok


# ---------------------------------------------------------------- Stage 3
async def _stream(bridge: Bridge, agent: str, pcm24k: bytes, chunk_s: float = 0.1) -> None:
    """Send 24 kHz PCM to a page's virtual mic, paced in real time."""
    step = int(GEMINI_OUT_RATE * chunk_s) * 2
    t0 = time.monotonic()
    for i, off in enumerate(range(0, len(pcm24k), step)):
        bridge.send_pcm(agent, pcm24k[off:off + step])
        await asyncio.sleep(max(0.0, t0 + (i + 1) * chunk_s - time.monotonic()))


async def _tone_check(bridge: Bridge, captured: dict, src: str, dst: str, seconds: float) -> bool:
    captured[dst] = bytearray()
    await asyncio.sleep(1.0)
    noise = rms(bytes(captured[dst]))
    captured[dst] = bytearray()
    await _stream(bridge, src, tone(TONE_HZ, seconds, GEMINI_OUT_RATE))
    await asyncio.sleep(0.8)
    got = bytes(captured[dst])
    tail = got[int(0.5 * GEMINI_IN_RATE) * 2:]          # skip WebRTC warm-up
    level, ratio = rms(tail), tone_ratio(tail, TONE_HZ, GEMINI_IN_RATE)
    ok = level > max(0.01, noise * 3) and ratio > 0.3
    print(f"  {src} mic -> {dst} capture: {duration_s(got, GEMINI_IN_RATE):.1f}s received, "
          f"rms={level:.3f} (noise {noise:.3f}), {TONE_HZ:.0f} Hz energy={ratio:.0%}  -> {'PASS' if ok else 'FAIL'}")
    write_wav(OUT / f"tone_{src}_to_{dst}.wav", got, GEMINI_IN_RATE)
    return ok


async def tone_test(cfg: dict, seconds: float) -> bool:
    captured: dict[str, bytearray] = {"agent_a": bytearray(), "agent_b": bytearray()}
    bridge = Bridge(["agent_a", "agent_b"], on_pcm=lambda a, pcm: captured[a].extend(pcm))
    servers = [await serve(bridge.app, cfg["ports"]["bridge"], "audio bridge")]
    bm = BrowserManager(cfg, bridge)
    try:
        await bm.start()
        await bm.join_both()
        for a in captured:
            if not await bridge.wait_connected(a, 20):
                print(f"FAIL: {a} page never connected to the bridge")
                return False
        print("Waiting for remote audio tracks on both sides...")
        end = time.monotonic() + 30
        while time.monotonic() < end and not all(bridge.channels[a].remote_tracks for a in captured):
            await asyncio.sleep(0.5)
        print(f"Injecting a {TONE_HZ:.0f} Hz tone for {seconds:.0f}s each way:")
        ok1 = await _tone_check(bridge, captured, "agent_a", "agent_b", seconds)
        ok2 = await _tone_check(bridge, captured, "agent_b", "agent_a", seconds)
        print("PASS: audio bridge works both ways" if ok1 and ok2 else "FAIL (WAVs in out/ for inspection)")
        for p in bm.profiles:
            await p.leave()
        return ok1 and ok2
    finally:
        await bm.stop()
        for s, _ in servers:
            s.should_exit = True


async def selftest(cfg: dict, seconds: float) -> bool:
    """Bridge self-test without Zencastr: virtual mic -> real WebRTC loopback -> capture -> Python."""
    captured: dict[str, bytearray] = {"agent_a": bytearray()}
    bridge = Bridge(["agent_a"], on_pcm=lambda a, pcm: captured[a].extend(pcm))
    servers = [await serve(bridge.app, cfg["ports"]["bridge"], "audio bridge")]
    bm = BrowserManager(cfg, bridge)
    p = bm.a
    p.user_data_dir = str(ROOT / "profiles" / "_selftest")
    try:
        await p.launch(await _pw(bm), inject=True)
        await p.page.goto(f"http://127.0.0.1:{cfg['ports']['bridge']}/selftest")
        if not await bridge.wait_connected("agent_a", 15):
            print("FAIL: page did not connect to the bridge")
            return False
        await asyncio.sleep(2)
        info = await p.page.evaluate("window.__selftest")
        devices = await p.page.evaluate("navigator.mediaDevices.enumerateDevices().then(d => d.map(x => x.kind + ':' + x.label))")
        print(f"  getUserMedia(audio+video) -> {info}")
        print(f"  enumerateDevices -> {devices}")
        cam_off = isinstance(info, dict) and info.get("videoTracks") == 0 and not any(d.startswith("videoinput") for d in devices)
        print(f"  camera off: {'PASS' if cam_off else 'FAIL'}")
        ok = await _tone_check(bridge, captured, "agent_a", "agent_a", seconds)
        print("PASS: virtual mic + WebRTC capture bridge works" if ok and cam_off else "FAIL")
        return ok and cam_off
    finally:
        await p.close()
        if bm._pw_cm:
            await bm._pw_cm.__aexit__(None, None, None)
        for s, _ in servers:
            s.should_exit = True


async def _pw(bm: BrowserManager):
    from playwright.async_api import async_playwright
    bm._pw_cm = async_playwright()
    bm.pw = await bm._pw_cm.__aenter__()
    return bm.pw


# ---------------------------------------------------------------- Stage 4
async def _collect_turn(agent: GeminiAgent, buf: bytearray, timeout: float, quiet_s: float = 2.5) -> None:
    """Wait until the agent produced audio and then stayed quiet for quiet_s."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        await asyncio.sleep(0.2)
        if buf and time.monotonic() - agent.speaking_until > quiet_s:
            return


async def agent_test(cfg: dict) -> bool:
    """Aarav alone: text -> Hindi audio, then that audio fed back as 16 kHz input -> audio reply."""
    out = bytearray()
    lines: list[str] = []
    agent = GeminiAgent("agent_a", cfg["agents"]["agent_a"]["name"], cfg["agents"]["agent_b"]["name"],
                        cfg["secrets"]["agent_a"], cfg["agents"]["agent_a"]["voice"], cfg,
                        on_audio=lambda _a, pcm: out.extend(pcm),
                        on_transcript=lambda _a, t: lines.append(t))
    topic = personas.pick_topic(cfg["session"]["topics"])
    agent.start(topic)
    try:
        end = time.monotonic() + 60
        while not agent.connected and time.monotonic() < end:
            await asyncio.sleep(0.2)
        if not agent.connected:
            print(f"FAIL: could not connect ({agent.last_error})")
            return False
        print(f"Connected to {cfg['gemini']['model']}. Topic: {topic}. Asking Aarav to start (text in)...")
        agent.send_text(personas.kickoff(agent.friend, topic))
        await _collect_turn(agent, out, 45)
        first = bytes(out)
        p1 = write_wav(OUT / "agent_test_1_text_in.wav", first, GEMINI_OUT_RATE)
        print(f"  reply 1: {duration_s(first, GEMINI_OUT_RATE):.1f}s audio -> {p1}")
        if not first:
            print("FAIL: no audio received")
            return False

        print("Feeding that audio back as 16 kHz microphone input (audio in)...")
        out.clear()
        mic = resample(first, GEMINI_OUT_RATE, GEMINI_IN_RATE) + bytes(int(GEMINI_IN_RATE * 2.0) * 2)
        step = int(GEMINI_IN_RATE * 0.1) * 2
        t0 = time.monotonic()
        agent.speaking_until = 0.0   # allow input right away for this test
        for i, off in enumerate(range(0, len(mic), step)):
            agent.send_audio(mic[off:off + step])
            await asyncio.sleep(max(0.0, t0 + (i + 1) * 0.1 - time.monotonic()))
        await _collect_turn(agent, out, 45)
        second = bytes(out)
        p2 = write_wav(OUT / "agent_test_2_audio_in.wav", second, GEMINI_OUT_RATE)
        print(f"  reply 2: {duration_s(second, GEMINI_OUT_RATE):.1f}s audio -> {p2}")
        for t in lines:
            print(f"  Aarav said: {t}")
        ok = bool(first) and bool(second)
        print("PASS: two-way audio with Gemini Live" if ok else "FAIL: no reply to audio input")
        if sys.platform == "win32":
            print(f'Listen: start "" "{p1}"   and   start "" "{p2}"')
        return ok
    finally:
        await agent.stop()


# ---------------------------------------------------------------- Stage 5 (offline)
class _Line:
    """A paced 'phone line': 24 kHz agent speech in, 100 ms 16 kHz chunks out in real time."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def push(self, pcm24k: bytes) -> None:
        self.buf.extend(resample(pcm24k, GEMINI_OUT_RATE, GEMINI_IN_RATE))

    def pop(self, n_bytes: int) -> bytes:
        chunk = bytes(self.buf[:n_bytes])
        del self.buf[:n_bytes]
        return chunk + bytes(n_bytes - len(chunk))


async def duo_test(cfg: dict, seconds: float) -> bool:
    """Aarav <-> Meera talking through paced in-process audio lines (no browser)."""
    import numpy as np
    from .audio import float_to_pcm, pcm_to_float

    lines = {"agent_a": _Line(), "agent_b": _Line()}
    said: list[str] = []
    agents: dict[str, GeminiAgent] = {}

    def on_audio(a: str, pcm: bytes) -> None:
        lines[a].push(pcm)

    def on_interrupted(a: str) -> None:
        lines[a].buf.clear()

    for a, o in (("agent_a", "agent_b"), ("agent_b", "agent_a")):
        agents[a] = GeminiAgent(a, cfg["agents"][a]["name"], cfg["agents"][o]["name"], cfg["secrets"][a],
                                cfg["agents"][a]["voice"], cfg, on_audio=on_audio, on_interrupted=on_interrupted,
                                on_transcript=lambda ag, t: said.append(f"{agents[ag].name}: {t}"))
    topic = personas.pick_topic(cfg["session"]["topics"])
    for g in agents.values():
        g.start(topic)
    mix = bytearray()
    overlap_ticks = talk_ticks = 0
    try:
        end = time.monotonic() + 60
        while not all(g.connected for g in agents.values()) and time.monotonic() < end:
            await asyncio.sleep(0.2)
        if not all(g.connected for g in agents.values()):
            print("FAIL: " + "; ".join(f"{g.name}: {g.status} {g.last_error}" for g in agents.values()))
            return False
        print(f"Both connected. Topic: {topic}. Talking for {seconds:.0f}s...")
        agents["agent_a"].send_text(personas.kickoff(agents["agent_b"].name, topic))
        n = int(GEMINI_IN_RATE * 0.1) * 2
        t0 = time.monotonic()
        tick = 0
        while time.monotonic() - t0 < seconds:
            a_out, b_out = lines["agent_a"].pop(n), lines["agent_b"].pop(n)
            agents["agent_b"].send_audio(a_out)   # Meera hears Aarav
            agents["agent_a"].send_audio(b_out)   # Aarav hears Meera
            la, lb = rms(a_out) > 0.01, rms(b_out) > 0.01
            talk_ticks += la or lb
            overlap_ticks += la and lb
            mix.extend(float_to_pcm(np.clip(pcm_to_float(a_out) + pcm_to_float(b_out), -1, 1)))
            tick += 1
            await asyncio.sleep(max(0.0, t0 + tick * 0.1 - time.monotonic()))
    finally:
        for g in agents.values():
            await g.stop()
    path = write_wav(OUT / "duo_test.wav", bytes(mix), GEMINI_IN_RATE)
    for line in said:
        print("  " + line)
    turns = {g.name: sum(1 for s in said if s.startswith(g.name + ":")) for g in agents.values()}
    overlap = overlap_ticks / max(1, talk_ticks)
    ok = all(v >= 2 for v in turns.values()) and overlap < 0.15
    print(f"Turns: {turns} · speech overlap {overlap:.0%} · recording: {path}")
    print("PASS: natural turn-taking" if ok else "CHECK: few turns or lots of overlap; listen to the WAV")
    return ok
