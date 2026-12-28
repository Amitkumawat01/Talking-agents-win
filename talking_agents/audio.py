"""Small numpy audio helpers (16-bit mono PCM everywhere)."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

GEMINI_IN_RATE = 16000   # Live API input: 16 kHz, 16-bit, little-endian PCM
GEMINI_OUT_RATE = 24000  # Live API output: 24 kHz, 16-bit, little-endian PCM


def pcm_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    x = pcm_to_float(pcm[: len(pcm) - len(pcm) % 2])
    return float(np.sqrt(np.mean(x * x))) if x.size else 0.0


def duration_s(pcm: bytes, rate: int) -> float:
    return len(pcm) / 2 / rate


def resample(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linear-interpolation resampler (fine for speech; avoids heavy deps)."""
    if src_rate == dst_rate or not pcm:
        return pcm
    x = pcm_to_float(pcm)
    n_out = int(round(x.size * dst_rate / src_rate))
    if n_out <= 0:
        return b""
    t_out = np.arange(n_out) * (src_rate / dst_rate)
    return float_to_pcm(np.interp(t_out, np.arange(x.size), x))


def tone(freq: float, seconds: float, rate: int, amp: float = 0.4) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    return float_to_pcm(amp * np.sin(2 * np.pi * freq * t))


def tone_ratio(pcm: bytes, freq: float, rate: int) -> float:
    """Fraction of signal energy within +/-15 Hz of `freq` (0..1)."""
    x = pcm_to_float(pcm)
    if x.size < rate // 10:
        return 0.0
    x = x * np.hanning(x.size)
    spec = np.abs(np.fft.rfft(x)) ** 2
    freqs = np.fft.rfftfreq(x.size, 1 / rate)
    total = spec.sum()
    if total <= 0:
        return 0.0
    band = spec[(freqs > freq - 15) & (freqs < freq + 15)].sum()
    return float(band / total)


def write_wav(path: str | Path, pcm: bytes, rate: int) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return path
