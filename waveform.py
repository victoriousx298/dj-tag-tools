"""Waveform peaks for the player: decode with ffmpeg, keep the loudest sample of each slice.

Computed on demand (never while a playlist is being loaded). The peaks live in memory only, keyed by
path + size + mtime, so nothing stays on disk: closing the tool (or a crash) discards them.
"""
from __future__ import annotations

import hashlib
import subprocess
import threading
from pathlib import Path

import convert_tool as ct

BINS = 1000
RATE = 8000   # mono, plenty for a picture of the track
MAX_CACHED = 300   # tracks; the oldest are dropped first
_cache: dict[str, list[int]] = {}
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _key(path: Path) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}|{BINS}".encode()).hexdigest()


def compute(path: Path, bins: int = BINS) -> list[int]:
    """Peak height 0..255 for each of `bins` equal slices of the track."""
    import numpy as np
    if not ct.FFMPEG:
        raise RuntimeError("ffmpeg is not installed")
    r = subprocess.run([ct.FFMPEG, "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(RATE),
                        "-f", "s16le", "-"], capture_output=True, timeout=180)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError((r.stderr.decode(errors="replace").strip() or "could not decode")[:200])
    x = np.abs(np.frombuffer(r.stdout, dtype="<i2").astype(np.float32))
    if x.size < bins:
        x = np.pad(x, (0, bins - x.size))
    edges = np.linspace(0, x.size, bins + 1).astype(int)
    peaks = np.maximum.reduceat(x, edges[:-1])
    top = float(np.percentile(peaks, 99.5)) or 1.0   # ignore one stray click, so the picture is not flat
    return [int(v) for v in np.clip(peaks / top, 0, 1) * 255]


def get(path: str | Path) -> list[int]:
    """Peaks from memory; computes (once, even for concurrent requests) when missing."""
    p = Path(path)
    key = _key(p)
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if key in _cache:
            return _cache[key]
        peaks = compute(p)
        with _guard:
            _cache[key] = peaks
            while len(_cache) > MAX_CACHED:
                _cache.pop(next(iter(_cache)))
        return peaks
