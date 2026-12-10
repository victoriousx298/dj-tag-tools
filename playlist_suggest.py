"""Which playlists to suggest for a track, based on its genre tags.

Only playlists the picker offers are ever suggested: normal (not smart) playlists inside the folders
*Club and *mobile DJ & Charts.

Logic 1 (learned): of all your tracks with genre G, which of those playlists hold the biggest share?
Logic 2 (fallback): the genre appears in the playlist's name or in the name of its sub-folder.
"""
from __future__ import annotations

import genre_clean

FOLDERS = ("*club", "*mobile dj & charts")
MIN_COUNT = 3      # a playlist needs at least this many tracks of the genre to count as learned
MIN_SHARE = 0.05   # ... and at least this share of all your tracks with that genre


def mark_allowed(tree: list[dict]) -> list[dict]:
    """Add 'ok' (True = may be offered or suggested) to every entry of music_app.playlist_tree()."""
    by = {p["id"]: p for p in tree}
    for p in tree:
        ok = False
        if not p["folder"] and p["add"]:
            q = by.get(p["parent"])
            while q and not ok:
                ok = q["folder"] and q["name"].strip().lower() in FOLDERS
                q = by.get(q["parent"])
        p["ok"] = ok
    return tree


def build_index(raw: dict) -> dict:
    """raw = {'lib': {genre field: tracks}, 'pl': {playlist id: {genre field: tracks}}} -> counts per normalised genre."""
    def per_key(d):
        out: dict[str, int] = {}
        for field, n in d.items():
            for g in set(genre_clean.split_genres(field)):
                k = genre_clean.key(g)
                if k:
                    out[k] = out.get(k, 0) + n
        return out
    return {"lib": per_key(raw["lib"]), "pl": {pid: per_key(d) for pid, d in raw["pl"].items()}}


def suggest(index: dict | None, tree: list[dict], field: str, limit: int = 3) -> list[dict]:
    """[{id, why: 'learned'|'name', genre, pct, count}] best first, at most `limit`."""
    genres = genre_clean.split_genres(field)
    if not genres:
        return []
    by = {p["id"]: p for p in tree}
    allowed = [p for p in tree if p.get("ok")]
    best: dict[str, dict] = {}
    if index:
        for p in allowed:
            have = index["pl"].get(p["id"], {})
            for g in genres:
                k = genre_clean.key(g)
                n, total = have.get(k, 0), index["lib"].get(k, 0)
                if n >= MIN_COUNT and total and n / total >= MIN_SHARE:
                    s = {"id": p["id"], "why": "learned", "genre": g, "pct": round(100 * n / total), "count": n}
                    if p["id"] not in best or s["pct"] > best[p["id"]]["pct"]:
                        best[p["id"]] = s
    out = sorted(best.values(), key=lambda s: (-s["pct"], by[s["id"]]["name"].lower()))[:limit]
    if len(out) < limit:   # fallback: the genre is in the playlist's name or the name of a sub-folder
        taken = {s["id"] for s in out}
        for p in allowed:
            if p["id"] in taken:
                continue
            names, q = [p["name"]], by.get(p["parent"])
            while q and q["name"].strip().lower() not in FOLDERS:
                names.append(q["name"]); q = by.get(q["parent"])
            hay = [genre_clean.key(n) for n in names]
            for g in genres:
                k = genre_clean.key(g)
                if len(k) >= 4 and any(k in h for h in hay):
                    out.append({"id": p["id"], "why": "name", "genre": g, "pct": None, "count": 0}); taken.add(p["id"]); break
            if len(out) >= limit:
                break
    return out[:limit]
