"""A tiny fake Zencastr studio for integration tests: Join, Record, Stop recording, upload %, Leave.

Every UI event is posted back to the server with a timestamp so tests can check the order/timing.
The guest ("Naina" by default) can be made to join late with join_delays.
"""
from __future__ import annotations

import time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Fake Zencastr</title></head><body>
<h3>Fake Zencastr studio</h3>
<div id="lobby"><input placeholder="Your name" id="name"><button id="join">Join</button></div>
<div id="room" style="display:none">
  <div id="people">__NAMES__</div>
  <button id="rec">Record</button><button id="stop" style="display:none">Stop recording</button>
  <span id="upload" style="display:none"></span>
  <button id="leave">Leave</button>
</div>
<p id="left" style="display:none">You left the studio</p>
<script>
const $ = (id) => document.getElementById(id);
let me = '';
const ev = (type, extra) => fetch('/event', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                              body: JSON.stringify({type, who: me, ...(extra || {})})});
$('join').onclick = async () => {
  me = $('name').value || 'anon';
  $('join').style.display = 'none';
  const r = await (await fetch('/join_delay?name=' + encodeURIComponent(me))).json();
  ev('join_click');
  setTimeout(async () => {
    // real WebRTC loopback so the bridge sees a connected PC + remote audio track
    const mic = await navigator.mediaDevices.getUserMedia({audio: true});
    const pc1 = new RTCPeerConnection(), pc2 = new RTCPeerConnection();
    pc1.onicecandidate = (e) => e.candidate && pc2.addIceCandidate(e.candidate);
    pc2.onicecandidate = (e) => e.candidate && pc1.addIceCandidate(e.candidate);
    mic.getTracks().forEach((t) => pc1.addTrack(t, mic));
    await pc1.setLocalDescription(await pc1.createOffer());
    await pc2.setRemoteDescription(pc1.localDescription);
    await pc2.setLocalDescription(await pc2.createAnswer());
    await pc1.setRemoteDescription(pc2.localDescription);
    $('lobby').style.display = 'none'; $('room').style.display = 'block';
    ev('joined');
  }, r.delay_ms);
};
$('rec').onclick = () => { $('rec').style.display = 'none'; $('stop').style.display = ''; ev('record_start'); };
$('stop').onclick = () => {
  $('stop').style.display = 'none'; ev('record_stop');
  let pct = 0; $('upload').style.display = '';
  const t = setInterval(() => {
    pct += 25; $('upload').textContent = 'Uploading ' + pct + '%';
    if (pct >= 100) { clearInterval(t); $('upload').style.display = 'none'; $('rec').style.display = ''; ev('upload_done'); }
  }, 700);
};
$('leave').onclick = () => { ev('leave'); $('room').style.display = 'none'; $('left').style.display = ''; };
</script></body></html>"""

LOGIN = "<!DOCTYPE html><html><body><h3>Fake Zencastr login</h3><input placeholder='email'></body></html>"


def make_app(names: list[str], join_delays: dict[str, float] | None = None):
    events: list[dict] = []
    delays = join_delays or {}
    app = FastAPI()

    @app.get("/room", response_class=HTMLResponse)
    async def room() -> str:
        return PAGE.replace("__NAMES__", " · ".join(names))

    @app.get("/login", response_class=HTMLResponse)
    async def login() -> str:
        events.append({"type": "login_page", "t": time.time()})
        return LOGIN

    @app.get("/join_delay")
    async def join_delay(name: str) -> dict:
        return {"delay_ms": int(delays.get(name, 0.5) * 1000)}

    @app.post("/event")
    async def event(body: dict) -> dict:
        events.append({**body, "t": time.time()})
        return {"ok": True}

    return app, events
