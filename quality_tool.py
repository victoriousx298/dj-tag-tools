"""Estimate the real frequency cutoff (lowpass) of an audio file, like reading it off a Spek spectrogram.

Low-bitrate or transcoded MP3s have a sharp lowpass (e.g. 16 kHz for 128 kbps). We decode with ffmpeg,
average the power spectrum over the whole track and find where it falls to the noise floor.
Read-only: never touches the file. Results are cached in .quality_cache.json (keyed by path, size, mtime).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Optional

import numpy as np

RATE = 44100          # everything is resampled to this, so the highest measurable cutoff is ~22 kHz
NFFT = 4096
MAX_FRAMES = 600      # frames sampled evenly over the track
CACHE_FILE = Path(__file__).resolve().parent / ".quality_cache.json"
_lock = threading.Lock()


def ffmpeg_path() -> Optional[str]:
    return shutil.which("ffmpeg") or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if Path(p).is_file()), None)


def cutoff_hz(samples: np.ndarray) -> Optional[float]:
    """Highest frequency (Hz) that still carries signal, from one channel of float samples at RATE."""
    found = measure(samples)
    return found[0] if found else None


def _buried_edge(db: np.ndarray, freqs: np.ndarray) -> Optional[float]:
    """A lowpass that later noise filled up again: a step down into a FLAT noise band (too small for a cliff)."""
    kHz = int(1000 / (freqs[1] - freqs[0]))
    best = None
    for j in range(int(np.searchsorted(freqs, 11000)), int(np.searchsorted(freqs, 19100))):
        above = db[j + kHz // 10: int(np.searchsorted(freqs, 21000))]
        step = db[j - kHz: j].mean() - above[:kHz].mean()
        flat = np.ptp([above[i:i + kHz // 2].mean() for i in range(0, len(above) - kHz // 2 + 1, kHz // 2)])
        if step >= 12 and flat <= 4 and (best is None or step > best[0]):
            best = (step, float(freqs[j]))
    return best[1] if best else None


def measure(samples: np.ndarray) -> Optional[tuple[float, bool]]:
    """(cutoff in Hz, True if there is a clear edge) for one channel, or None if there is too little audio."""
    n = (len(samples) - NFFT) // (NFFT // 2) + 1
    if n < 8:
        return None
    idx = np.unique(np.linspace(0, n - 1, min(n, MAX_FRAMES)).astype(int))
    win = np.hanning(NFFT).astype(np.float32)
    frames = np.stack([samples[i * (NFFT // 2): i * (NFFT // 2) + NFFT] * win for i in idx])
    rms = np.sqrt((frames ** 2).mean(axis=1))
    frames = frames[rms > max(rms.max() * 0.02, 1e-5)]      # ignore silence / fades
    if len(frames) < 4:
        return None
    power = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(power + 1e-12)
    k = 9                                                      # smooth ~ +-90 Hz so single peaks don't count
    db = np.convolve(np.pad(db, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
    freqs = np.fft.rfftfreq(NFFT, 1 / RATE)
    hi = freqs >= 10000
    # 1) a lowpass shows up as a cliff: find the steepest drop over ~200 Hz above 10 kHz
    w = 20
    drop = db[:-w] - db[w:]
    cand = np.where(hi[:-w])[0]
    if len(cand):
        j = cand[np.argmax(drop[cand])]
        if drop[j] >= 15:
            return float(freqs[j + w // 2]), True
    edge = _buried_edge(db, freqs)
    if edge:
        return edge, True
    # 2) no cliff: report the top of the signal above the noise floor (about the Nyquist limit for full-band files)
    floor = np.percentile(db[hi], 5)
    above = np.where((db > floor + 10) & hi)[0]
    # nothing stands out above the floor: the spectrum is flat right up to the top
    return float(freqs[above[-1]] if len(above) else freqs[-1]), False


def analyse(path: str) -> dict:
    """{'khz': 16.0, 'label': '16 kHz', 'soft': False} or {'error': ...}.
    soft: the treble just fades out without a clear edge, so a low value says nothing about the encoding."""
    ff = ffmpeg_path()
    if not ff:
        return {"error": "ffmpeg not installed (brew install ffmpeg)"}
    try:
        raw = subprocess.run([ff, "-v", "error", "-i", path, "-vn", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"],
                             capture_output=True, timeout=180, check=True).stdout
    except subprocess.CalledProcessError as e:
        return {"error": (e.stderr or b"decode failed").decode(errors="replace").strip()[:120]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    stereo = np.frombuffer(raw, dtype=np.float32)
    # each channel on its own: mixing down can cancel treble that is really there
    found = [m for m in (measure(stereo[0::2]), measure(stereo[1::2])) if m]
    if not found:
        return {"error": "not enough audio"}
    hz, hard = max(found)
    khz = round(hz / 500) * 0.5                                 # nearest 0.5 kHz
    full = khz >= 21.0
    return {"khz": khz, "label": ("≥21 kHz" if full else f"{khz:g} kHz"), "soft": not hard and not full}


def _key(path: str) -> str:
    st = Path(path).stat()
    return f"2|{path}|{st.st_size}|{int(st.st_mtime)}"   # 2: version of the measurement


def _load() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text())
    except Exception:
        return {}


def cached_analyse(path: str) -> dict:
    key = _key(path)
    with _lock:
        hit = _load().get(key)
    if hit:
        return hit
    res = analyse(path)
    if "error" not in res:
        with _lock:
            c = _load(); c[key] = res
            tmp = CACHE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(c))
            os.replace(tmp, CACHE_FILE)
    return res
