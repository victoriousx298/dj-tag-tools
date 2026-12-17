"""Match downloaded files (artist, title, length) to Spotify queue tracks. Pure functions, no I/O."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

SURE = 0.82        # score at or above this, with a clear lead over the next candidate, counts as a match
MAYBE = 0.6        # below this: no suggestion at all
_FEAT = re.compile(r"\s*[\(\[]?\s*(feat\.?|ft\.?|featuring|with)\s+[^\)\]]*[\)\]]?", re.I)
_NOISE = re.compile(r"\b(original mix|radio edit|extended mix|remastered( \d{4})?|\d{4} remaster|explicit|clean)\b", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = _FEAT.sub(" ", s)
    s = _NOISE.sub(" ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _sim(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    tok = len(ta & tb) / max(len(ta | tb), 1)
    return max(SequenceMatcher(None, a, b).ratio(), tok, 0.9 if (a in b or b in a) and min(len(a), len(b)) >= 4 else 0)


def _artist_sim(file_artist: str, artists: list[str]) -> float:
    if not artists:
        return 0.0
    whole = _sim(file_artist, " ".join(artists))
    first = max(_sim(file_artist, a) for a in artists)
    parts = [p for p in re.split(r",|&| x | and |/|;", file_artist or "", flags=re.I) if p.strip()]
    each = sum(max(_sim(p, a) for a in artists) for p in parts) / len(parts) if parts else 0
    return max(whole, first * 0.95, each)


def score(f: dict, t: dict) -> float:
    """f: {artist, title, seconds}; t: Spotify track {name, artists, seconds}. 0..1"""
    s = 0.6 * _sim(f.get("title", ""), t.get("name", "")) + 0.3 * _artist_sim(f.get("artist", ""), t.get("artists", []))
    fs, ts = float(f.get("seconds") or 0), float(t.get("seconds") or 0)
    if fs and ts:
        d = abs(fs - ts)
        s += 0.1 if d <= 3 else 0.05 if d <= 10 else -0.1 if d > 30 else 0
    else:
        s += 0.05
    return round(max(min(s, 1.0), 0.0), 3)


def best(f: dict, tracks: list[dict]) -> dict:
    """{uri, score, sure, candidates:[{uri, score}]} for one file; uri '' when nothing is close."""
    ranked = sorted(((score(f, t), t["uri"]) for t in tracks), reverse=True)
    ranked = [r for r in ranked if r[0] >= MAYBE][:5]
    if not ranked:
        return {"uri": "", "score": 0, "sure": False, "candidates": []}
    top = ranked[0]
    lead = top[0] - (ranked[1][0] if len(ranked) > 1 and ranked[1][1] != top[1] else 0)
    return {"uri": top[1], "score": top[0], "sure": top[0] >= SURE and lead >= 0.08,
            "candidates": [{"uri": u, "score": s} for s, u in ranked]}


def match_all(files: list[dict], tracks: list[dict]) -> dict:
    """files: [{id, artist, title, seconds}] -> {id: best(...)}. One track is given to one file only (the best-scoring)."""
    res = {f["id"]: best(f, tracks) for f in files}
    owner: dict[str, tuple[float, object]] = {}
    for fid, m in res.items():
        if m["uri"] and (m["uri"] not in owner or m["score"] > owner[m["uri"]][0]):
            owner[m["uri"]] = (m["score"], fid)
    for fid, m in res.items():
        if m["uri"] and owner[m["uri"]][1] != fid:
            m["sure"] = False   # another file claims this track more strongly: ask
    return res
