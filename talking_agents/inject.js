// Talking-Agents audio bridge, injected into every page before page scripts run.
//  * Virtual mic: getUserMedia() returns a MediaStream fed by Web Audio
//    (MediaStreamAudioDestinationNode). Python streams 24 kHz 16-bit PCM into it
//    over a local WebSocket.
//  * Remote capture: every incoming WebRTC audio track is mixed, downsampled to
//    16 kHz 16-bit PCM and streamed back to Python over the same WebSocket.
//  * Camera stays off: video-only requests are refused, video is stripped.
// __TA_CONFIG__ is replaced by Python with {wsUrl, agent, outRate, captureRate}.
(() => {
  if (window.__TA_INSTALLED__) return;
  if (window.top !== window) return;          // top frame only
  window.__TA_INSTALLED__ = true;
  const CFG = __TA_CONFIG__;
  const log = (...a) => console.log('[TA]', ...a);

  // ---------------------------------------------------------------- WebSocket
  let ws = null, wsOpen = false;
  const pending = [];
  function send(obj) {
    const msg = JSON.stringify(obj);
    if (wsOpen) { try { ws.send(msg); } catch (e) {} }
    else if (pending.length < 50) pending.push(msg);
  }
  function connect() {
    try { ws = new WebSocket(CFG.wsUrl); } catch (e) { setTimeout(connect, 1000); return; }
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      wsOpen = true;
      ws.send(JSON.stringify({type: 'hello', agent: CFG.agent, url: location.href}));
      while (pending.length) ws.send(pending.shift());
    };
    ws.onclose = () => { wsOpen = false; setTimeout(connect, 1000); };
    ws.onerror = () => {};
    ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        const m = JSON.parse(ev.data);
        if (m.type === 'clear') clearPlayback();
        else if (m.type === 'ping') send({type: 'pong', t: m.t});
      } else {
        enqueuePcm(new Int16Array(ev.data));
      }
    };
  }

  // ---------------------------------------------------------------- Audio graph
  let ctx = null, micDest = null, micGain = null, capGain = null, proc = null;
  let nextTime = 0;
  const playing = new Set();
  function ensureCtx() {
    if (ctx) { if (ctx.state === 'suspended') ctx.resume(); return ctx; }
    ctx = new AudioContext({latencyHint: 'interactive'});
    micDest = ctx.createMediaStreamDestination();
    micGain = ctx.createGain();
    micGain.connect(micDest);

    // Capture: remote tracks -> capGain -> ScriptProcessor -> (silent) destination
    capGain = ctx.createGain();
    proc = ctx.createScriptProcessor(4096, 1, 1);
    const ratio = ctx.sampleRate / CFG.captureRate;
    let leftover = new Float32Array(0), phase = 0, sumSq = 0, nSq = 0;
    proc.onaudioprocess = (e) => {
      const input = e.inputBuffer.getChannelData(0);
      e.outputBuffer.getChannelData(0).fill(0);
      // Box-filter decimation (anti-alias + resample); unconsumed samples carry over.
      const work = new Float32Array(leftover.length + input.length);
      work.set(leftover); work.set(input, leftover.length);
      const outLen = Math.max(0, Math.floor((work.length - phase) / ratio));
      const out = new Int16Array(outLen);
      let pos = phase;
      for (let i = 0; i < outLen; i++) {
        const start = Math.floor(pos), end = Math.min(work.length, Math.max(start + 1, Math.floor(pos + ratio)));
        let acc = 0;
        for (let j = start; j < end; j++) acc += work[j];
        const v = acc / (end - start);
        sumSq += v * v; nSq++;
        out[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
        pos += ratio;
      }
      const consumed = Math.floor(pos);
      leftover = work.slice(consumed);
      phase = pos - consumed;
      if (wsOpen && out.length) { try { ws.send(out.buffer); } catch (err) {} }
    };
    capGain.connect(proc);
    proc.connect(ctx.destination);
    setInterval(() => {
      send({type: 'stats', capture_rms: nSq ? Math.sqrt(sumSq / nSq) : 0, remote_tracks: remoteTracks.size,
            ctx_state: ctx.state, queued_s: Math.max(0, nextTime - ctx.currentTime)});
      sumSq = 0; nSq = 0;
    }, 1000);
    log('audio graph ready @', ctx.sampleRate, 'Hz');
    return ctx;
  }

  function enqueuePcm(int16) {
    ensureCtx();
    if (!int16.length) return;
    const buf = ctx.createBuffer(1, int16.length, CFG.outRate);   // Web Audio resamples for us
    const ch = buf.getChannelData(0);
    for (let i = 0; i < int16.length; i++) ch[i] = int16[i] / 32768;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(micGain);
    const startAt = Math.max(ctx.currentTime + 0.04, nextTime);
    src.start(startAt);
    nextTime = startAt + buf.duration;
    playing.add(src);
    src.onended = () => playing.delete(src);
  }
  function clearPlayback() {
    for (const s of playing) { try { s.stop(); } catch (e) {} }
    playing.clear();
    nextTime = 0;
  }

  // ---------------------------------------------------------------- Virtual mic
  const md = navigator.mediaDevices;
  if (md && md.getUserMedia) {
    const origEnum = md.enumerateDevices.bind(md);
    md.getUserMedia = async function (constraints) {
      const wantsAudio = !!(constraints && constraints.audio);
      const wantsVideo = !!(constraints && constraints.video);
      send({type: 'gum', audio: wantsAudio, video: wantsVideo});
      if (!wantsAudio) throw new DOMException('Camera is disabled for this agent', 'NotAllowedError');
      ensureCtx();
      return new MediaStream([micDest.stream.getAudioTracks()[0].clone()]);
    };
    md.enumerateDevices = async function () {
      let devices = [];
      try { devices = await origEnum(); } catch (e) {}
      const fake = {deviceId: 'talking-agents-mic', groupId: 'talking-agents', kind: 'audioinput',
                    label: 'Talking-Agents Virtual Mic'};
      fake.toJSON = () => ({...fake});
      return [fake, ...devices.filter(d => d.kind === 'audiooutput')];   // no camera, only our mic
    };
  }

  // ---------------------------------------------------------------- Remote capture
  const remoteTracks = new Map();
  const pcs = new Map();
  let pcSeq = 0;
  function attachRemote(track) {
    if (track.kind !== 'audio' || remoteTracks.has(track.id)) return;
    ensureCtx();
    const ms = new MediaStream([track]);
    // Chrome only pulls remote WebRTC audio into Web Audio if a media element plays it too.
    const el = new Audio(); el.muted = true; el.srcObject = ms; el.play().catch(() => {});
    const node = ctx.createMediaStreamSource(ms);
    node.connect(capGain);
    remoteTracks.set(track.id, {node, el});
    send({type: 'remote_track', id: track.id, count: remoteTracks.size});
    track.addEventListener('ended', () => {
      try { node.disconnect(); } catch (e) {}
      el.srcObject = null;
      remoteTracks.delete(track.id);
      send({type: 'remote_track_ended', id: track.id, count: remoteTracks.size});
    });
  }
  const OrigPC = window.RTCPeerConnection;
  if (OrigPC) {
    class TAPeerConnection extends OrigPC {
      constructor(...args) {
        super(...args);
        const id = ++pcSeq;
        pcs.set(id, this);
        this.addEventListener('track', (e) => attachRemote(e.track));
        const report = () => {
          send({type: 'pc', id, ice: this.iceConnectionState, conn: this.connectionState});
          if (this.connectionState === 'closed') pcs.delete(id);
        };
        this.addEventListener('iceconnectionstatechange', report);
        this.addEventListener('connectionstatechange', report);
        send({type: 'pc', id, ice: this.iceConnectionState, conn: this.connectionState});
      }
    }
    window.RTCPeerConnection = TAPeerConnection;
    if (window.webkitRTCPeerConnection) window.webkitRTCPeerConnection = TAPeerConnection;
  }

  connect();
  // Create the audio graph early (autoplay is allowed by launch flags).
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ensureCtx);
  else ensureCtx();
})();
