"""More Tools > Create Spotify Playlist: read a track list (pasted text or a web page), find the tracks
on Spotify and make a public playlist of them."""
from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import spotify_client as sp
import track_match
import net

MAX_TRACKS = 300
_NUM = re.compile(r"^\s*(?:#?\d{1,3}[.):\]]?|\[\d{1,2}:\d{2}(?::\d{2})?\]|\d{1,2}:\d{2}(?::\d{2})?)\s+")
_SEP = re.compile(r"\s+[-–—]\s+|\t+|\s+\|\s+")


def parse_line(line: str) -> dict | None:
    """'1. Artist - Title', 'Artist – Title', 'Artist<TAB>Title', 'Title by Artist' -> {artist, title}"""
    s = html.unescape(line).strip().strip("•*·").strip()
    for _ in range(2):   # "01. [00:00] Artist - Title"
        s = _NUM.sub("", s).strip()
    if not s or len(s) > 200:
        return None
    parts = [p.strip() for p in _SEP.split(s) if p.strip()]
    parts = [p for p in parts if not re.fullmatch(r"\d{1,3}|\d{1,2}:\d{2}", p)]   # stray numbers / lengths
    if len(parts) >= 2:
        return {"artist": parts[0], "title": parts[1]}
    m = re.match(r"(.+?)\s+by\s+(.+)$", s, re.I)
    if m:
        return {"artist": m.group(2).strip(), "title": m.group(1).strip()}
    return None


def parse_text(text: str) -> list[dict]:
    out, seen = [], set()
    for line in text.splitlines():
        e = parse_line(line)
        if e:
            k = (track_match.norm(e["artist"]), track_match.norm(e["title"]))
            if k not in seen:
                seen.add(k); out.append(e)
    return out[:MAX_TRACKS]


class _Page(HTMLParser):
    """Collects table rows (cell texts), JSON-LD blocks and the visible text lines of a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.ld: list[str] = []
        self.lines: list[str] = []
        self._row = None; self._cell = None; self._skip = 0; self._in_ld = False; self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript"):
            self._skip += 1
            self._in_ld = tag == "script" and a.get("type") == "application/ld+json"
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag in ("br", "p", "li", "div", "h1", "h2", "h3", "h4", "tr"):
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1); self._in_ld = False
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join(" ".join(self._cell).split())); self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None
        if tag in ("p", "li", "div", "h1", "h2", "h3", "h4", "td", "tr"):
            self._flush()

    def handle_data(self, data):
        if self._skip:
            if self._in_ld:
                self.ld.append(data)
            return
        if self._cell is not None:
            self._cell.append(data)
        self._buf.append(data)

    def _flush(self):
        t = " ".join(" ".join(self._buf).split())
        if t:
            self.lines.append(t)
        self._buf = []


_ART = re.compile(r"artist|interpret|künstler|kuenstler|act\b|by\b", re.I)
_TIT = re.compile(r"title|titel|track|song|name", re.I)


def _from_tables(rows: list[list[str]]) -> list[dict]:
    for i, head in enumerate(rows):
        ai = next((k for k, c in enumerate(head) if _ART.search(c)), None)
        ti = next((k for k, c in enumerate(head) if _TIT.search(c) and k != ai), None)
        if ai is None or ti is None:
            continue
        out = [{"artist": r[ai], "title": r[ti]} for r in rows[i + 1:] if len(r) > max(ai, ti) and r[ai] and r[ti]]
        if len(out) >= 3:
            return out
    return []


def _from_ld(blocks: list[str]) -> list[dict]:
    out = []

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            if o.get("@type") == "MusicRecording" and o.get("name"):
                by = o.get("byArtist")
                by = by[0] if isinstance(by, list) and by else by
                artist = by.get("name") if isinstance(by, dict) else (by if isinstance(by, str) else "")
                if artist:
                    out.append({"artist": artist, "title": o["name"]})
            for v in o.values():
                walk(v)
    for b in blocks:
        try:
            walk(json.loads(b))
        except ValueError:
            continue
    return out


def parse_page(raw: str) -> list[dict]:
    p = _Page(); p.feed(raw); p.close()
    for found in (_from_ld(p.ld), _from_tables(p.rows), parse_text("\n".join(p.lines))):
        if len(found) >= 3:
            seen, out = set(), []
            for e in found:
                k = (track_match.norm(e["artist"]), track_match.norm(e["title"]))
                if k not in seen and k[0] and k[1]:
                    seen.add(k); out.append({"artist": e["artist"].strip(), "title": e["title"].strip()})
            return out[:MAX_TRACKS]
    return []


def fetch(url: str) -> str:
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("Give a web address starting with http:// or https://")
    req = urllib.request.Request(url.strip(), headers={"User-Agent": "Mozilla/5.0 (Macintosh) DJTagTools", "Accept-Language": "de,en"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=net.ssl_context()) as r:
            data = r.read(5_000_000)
            cs = r.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as e:
        raise ValueError(f"The page answered {e.code} {e.reason}") from None
    except urllib.error.URLError as e:
        raise ValueError(f"Could not open the page: {e.reason}") from None
    return data.decode(cs, "replace")


def read(text: str = "", url: str = "") -> list[dict]:
    if url:
        return parse_page(fetch(url))
    if re.fullmatch(r"\s*https?://\S+\s*", text or ""):
        return parse_page(fetch(text.strip()))
    return parse_text(text or "")


# ---------- Spotify ----------

def _main_artist(a: str) -> str:
    return re.split(r"\s+(?:feat\.?|ft\.?|featuring|x|und|and|&|with)\s+|,|/", a, maxsplit=1, flags=re.I)[0].strip()


def search(e: dict) -> dict:
    """{artist, title} -> {artist, title, track or None, score, sure}"""
    cand: list[dict] = []
    for q in (f'track:{e["title"]} artist:{_main_artist(e["artist"])}', f'{e["title"]} {_main_artist(e["artist"])}'):
        res = sp._call("GET", "/search?" + urllib.parse.urlencode({"q": q, "type": "track", "limit": 10}))
        cand = [sp.track_info(t) for t in (res.get("tracks") or {}).get("items") or [] if t]
        if cand:
            b = track_match.best({"artist": e["artist"], "title": e["title"], "seconds": 0}, cand)
            if b["uri"] and b["score"] >= 0.75:
                t = next(c for c in cand if c["uri"] == b["uri"])
                return {**e, "track": t, "score": b["score"], "sure": b["score"] >= 0.85,
                        "others": [c for c in cand if c["uri"] != t["uri"]][:4]}
    return {**e, "track": None, "score": 0, "sure": False, "others": cand[:4]}


def create(name: str, uris: list[str], description: str = "") -> dict:
    name = (name or "").strip()[:100]
    if not name:
        raise ValueError("Give the playlist a name.")
    uris = [u for u in dict.fromkeys(uris) if str(u).startswith("spotify:track:")]
    if not uris:
        raise ValueError("No tracks to add.")
    pl = sp._call("POST", "/me/playlists", {"name": name, "public": True, "description": description[:300]})
    sp.add(pl["id"], uris)
    return {"id": pl["id"], "url": (pl.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/playlist/{pl['id']}",
            "name": name, "count": len(uris)}
