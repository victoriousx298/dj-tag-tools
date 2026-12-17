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


# ---------- duplicates (Import: already in the Music library, or twice in the folder) ----------

def _words(s: str) -> set[str]:
    return {w for w in norm(s).split() if len(w) >= 3} or set(norm(s).split())


class LibraryIndex:
    """Library tracks indexed by title words, so a file is only compared with tracks that share one."""

    def __init__(self, tracks: list[dict]):
        self.tracks = tracks
        self.by_word: dict[str, list[int]] = {}
        for i, t in enumerate(tracks):
            for w in _words(t["name"]):
                self.by_word.setdefault(w, []).append(i)

    def find(self, f: dict, limit: int = 3) -> list[dict]:
        """Library tracks that are this file: [{..track, score, kind: 'same' | 'likely'}], best first."""
        words = sorted(_words(f.get("title", "")), key=lambda w: len(self.by_word.get(w, ())))
        cand: set[int] = set()
        for w in words[:3]:   # the rarest words are enough
            cand.update(self.by_word.get(w, ())[:2000])
        out = []
        for i in cand:
            t = self.tracks[i]
            kind = dupe_kind(f, {"name": t["name"], "artists": [t["artist"]], "seconds": t["seconds"]})
            if kind:
                out.append({**t, "kind": kind, "score": score(f, {"name": t["name"], "artists": [t["artist"]], "seconds": t["seconds"]})})
        out.sort(key=lambda x: (x["kind"] != "same", -x["score"]))
        return out[:limit]


_VERSION = re.compile(r"\b(remix|rmx|edit|bootleg|flip|vip|live|acoustic|instrumental|acapella|dub|rework|cover|slowed|sped up)\b", re.I)


def _version(title: str) -> str:
    """The version words of a title plus the words around 'remix' etc. ('' for the original)."""
    t = norm(title)
    return " ".join(sorted(set(t.split()) - set(norm(_VERSION.split(title)[0]).split()))) if _VERSION.search(t) else ""


def dupe_kind(f: dict, t: dict) -> str:
    """'same' = same artist and title (length within 3 s or unknown); 'likely' = very close; '' = different."""
    ft, tt = norm(f.get("title", "")), norm(t.get("name", ""))
    fa, ta = norm(f.get("artist", "")), norm(" ".join(t.get("artists", [])))
    fs, ts = float(f.get("seconds") or 0), float(t.get("seconds") or 0)
    close = not fs or not ts or abs(fs - ts) <= 3
    if ft and ft == tt and fa == ta and close:
        return "same"
    if _version(f.get("title", "")) != _version(t.get("name", "")):
        return ""   # a remix, edit or live take is another track
    s = score(f, t)
    if s >= 0.9 and (not fs or not ts or abs(fs - ts) <= 8):
        return "likely"
    return ""


def folder_dupes(files: list[dict]) -> dict:
    """files: [{id, artist, title, seconds}] -> {id: [other ids that are the same track]}"""
    out: dict = {}
    for i, a in enumerate(files):
        for b in files[i + 1:]:
            if dupe_kind(a, {"name": b.get("title", ""), "artists": [b.get("artist", "")], "seconds": b.get("seconds")}):
                out.setdefault(a["id"], []).append(b["id"]); out.setdefault(b["id"], []).append(a["id"])
    return out
