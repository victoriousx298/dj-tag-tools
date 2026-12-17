"""Genre suggestions from Last.fm tags (needs your own free API key: https://www.last.fm/api/account/create).

Only the artist and title are sent. Tags are kept only when they are real genres (on MusicBrainz's official genre
list) and widely used (Last.fm gives the top tag a count of 100). Results are cached in the MusicBrainz cache file.
"""
from __future__ import annotations

import json
import os
import ssl
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

import settings

API = "https://ws.audioscrobbler.com/2.0/"
MIN_COUNT = 25
MAX_TAGS = 5


def api_key() -> str:
    return (os.environ.get("LASTFM_API_KEY") or str(settings.load().get("lastfm_key") or "")).strip()


def _ctx() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _get(db, params: dict, ua: str) -> dict:
    url = API + "?" + urllib.parse.urlencode({**params, "format": "json"})
    db.execute("CREATE TABLE IF NOT EXISTS lastfm (url TEXT PRIMARY KEY, body TEXT, fetched TEXT)")
    key_free = url.replace(params["api_key"], "")   # the key is not stored in the cache
    row = db.execute("SELECT body FROM lastfm WHERE url=?", (key_free,)).fetchone()
    if row:
        return json.loads(row[0])
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=20, context=_ctx()) as r:
        body = r.read().decode("utf-8")
    db.execute("INSERT OR REPLACE INTO lastfm VALUES (?,?,?)", (key_free, body, datetime.now().isoformat()))
    db.commit()
    return json.loads(body)


def _tags(data: dict) -> list[tuple[str, int]]:
    raw = (data.get("toptags") or {}).get("tag") or []
    if isinstance(raw, dict):
        raw = [raw]
    return [(str(t.get("name", "")).lower(), int(t.get("count") or 0)) for t in raw]


def lookup(mb, artist: str, title: str) -> list[tuple[str, int]]:
    """[(genre, count)] best first; [] without a key, without a match or on any error (never blocks a row)."""
    key = api_key()
    if not key or not artist or not title:
        return []
    try:
        official = mb.genre_names
        found = _tags(_get(mb.db, {"method": "track.getTopTags", "artist": artist, "track": title, "autocorrect": 1, "api_key": key}, mb.ua))
        if not any(n in official and c >= MIN_COUNT for n, c in found):   # nothing usable on the track: use the artist's tags
            found = _tags(_get(mb.db, {"method": "artist.getTopTags", "artist": artist, "autocorrect": 1, "api_key": key}, mb.ua))
        out = [(n, c) for n, c in found if n in official and c >= MIN_COUNT]
        return sorted(out, key=lambda x: -x[1])[:MAX_TAGS]
    except Exception:
        return []
