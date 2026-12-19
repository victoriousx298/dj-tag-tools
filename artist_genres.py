"""Genre suggestions from how you tagged the same artist's other tracks in the Music app. Works offline.

A genre is suggested when at least 2 other songs of the artist carry it, and it is on at least 70 % of that artist's
tagged songs; at most the 3 most used are shown. Versions of one song (remix, edit, a second copy) count once.
"""
from __future__ import annotations

import re

import genre_clean
import genre_suggest

MIN_SONGS, MIN_SHARE = 2, 0.7
MAX_SHOWN = 3   # only the most used ones
_NOBODY = {"", "unknown artist", "unknown", "various artists", "various"}


def _artist(name: str) -> str:
    key = genre_suggest.primary_artist(name or "").strip().casefold()
    return "" if key in _NOBODY else key


def _song(title: str) -> str:
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]|\s+-\s+.*$", "", title or "")
    return t.strip().casefold() or (title or "").strip().casefold()


def build(tracks) -> dict:
    """tracks: music_app.read_genres() rows (index, id, genre field, title, artist) -> {artist: {song: {key: name}}}."""
    out: dict = {}
    for _, _, field, title, artist in tracks:
        a = _artist(artist)
        genres = {genre_clean.key(g): g for g in genre_clean.split_genres(field or "")}
        genres.pop("", None)
        if a and genres:
            out.setdefault(a, {}).setdefault(_song(title), {}).update(genres)
    return out


def suggest(index: dict, artist: str, title: str, have: str = "") -> list[dict]:
    """[{genre, count, of}] for genres the track (with the genre field `have`) does not have yet, best first."""
    songs = dict(index.get(_artist(artist), {}))
    songs.pop(_song(title), None)   # the track itself is no evidence
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    for genres in songs.values():
        for k, name in genres.items():
            counts[k] = counts.get(k, 0) + 1
            names[k] = name
    own = {genre_clean.key(g) for g in genre_clean.split_genres(have or "")}
    return [{"genre": names[k], "count": n, "of": len(songs)}
            for k, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))
            if n >= MIN_SONGS and n / len(songs) >= MIN_SHARE and k not in own][:MAX_SHOWN]
