"""Look a song up on English Wikipedia and read the genre field of its infobox.

Only the artist and the title are sent to Wikipedia, only when you press the button, one request at a time.
If the song has no page (or no genre there), the artist's page is used as a lower-confidence fallback.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import genre_clean

API = "https://en.wikipedia.org/w/api.php"
UA = "DJTagTools/1.0 (personal local tool; genre lookup)"   # generic on purpose: no personal details
MAX_GENRES = 6
_lock = threading.Lock()   # one request at a time
_cache: dict[str, dict] = {}

# ------------------------------------------------------------------ cleaning the search terms

_FEAT = re.compile(r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\b[^\)\]]*[\)\]]|\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.I)
_REMIX = re.compile(r"\s*[\(\[][^\)\]]*\b(?:remix|edit|mix|version|bootleg|rework|flip|vip|remaster(?:ed)?|live|radio)\b[^\)\]]*[\)\]]|\s+-\s+[^-]*\b(?:remix|edit|mix|version|remaster(?:ed)?)\b.*$", re.I)


def clean_title(title: str) -> str:
    t = _REMIX.sub("", _FEAT.sub("", title or "")).strip()
    return t or (title or "").strip()


def clean_artist(artist: str) -> str:
    a = _FEAT.sub("", artist or "")
    return re.split(r"\s*(?:,|&|;| x | and | vs\.? | feat\.?)\s*", a, maxsplit=1)[0].strip() or (artist or "").strip()


# ------------------------------------------------------------------ reading the infobox

def infobox_params(wikitext: str, kinds: tuple[str, ...]) -> dict[str, str] | None:
    """The top-level parameters of the first {{Infobox <kind> ...}} whose name starts with one of `kinds`."""
    m = re.search(r"\{\{\s*infobox\s+(" + "|".join(re.escape(k) for k in kinds) + r")\b", wikitext, re.I)
    if not m:
        return None
    i, depth, link, start, parts, n = m.start() + 2, 1, 0, m.start() + 2, [], len(wikitext)
    while i < n and depth:
        two = wikitext[i:i + 2]
        if two == "{{":
            depth += 1; i += 2; continue
        if two == "}}":
            depth -= 1; i += 2; continue
        if two == "[[":
            link += 1; i += 2; continue
        if two == "]]":
            link = max(0, link - 1); i += 2; continue
        if wikitext[i] == "|" and depth == 1 and not link:
            parts.append(wikitext[start:i]); start = i + 1
        i += 1
    parts.append(wikitext[start:i - 2 if not depth else i])
    out = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


_LISTS = ("hlist", "flatlist", "plainlist", "ubl", "unbulleted list", "bulleted list", "nowrap", "small", "plain list", "flat list")
_DROP = re.compile(r"\{\{\s*(?:efn|sfn|cite|citation|refn|note|r|harv|cn|citation needed)[^{}]*(?:\{\{[^{}]*\}\}[^{}]*)*\}\}", re.I)


def parse_genres(value: str) -> list[str]:
    """Plain genre names from the raw value of an infobox `genre` field."""
    v = re.sub(r"<!--.*?-->", "", value, flags=re.S)
    v = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", v, flags=re.S | re.I)
    v = _DROP.sub("", v)
    v = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", v)         # [[Page|shown]] -> shown (before the lists, which split on "|")
    for _ in range(4):   # unwrap list templates, innermost first
        v = re.sub(r"\{\{\s*(?:" + "|".join(re.escape(x) for x in _LISTS) + r")\s*\|([^{}]*)\}\}", lambda m: m.group(1).replace("|", "\n"), v, flags=re.I)
    v = re.sub(r"\{\{[^{}]*\}\}", "", v)                           # any other template
    v = re.sub(r"<br\s*/?>|<[^>]+>", "\n", v, flags=re.I)
    out, seen = [], set()
    for g in re.split(r"[\n*,;]+", v):
        g = re.sub(r"\s+", " ", g.replace("'''", "").replace("''", "")).strip(" .–-")
        g = re.sub(r"\s*\(.*?\)\s*$", "", g).strip()
        k = genre_clean.key(g)
        if g and k and k not in seen and len(g) < 40:
            seen.add(k); out.append(g[0].upper() + g[1:])
    return out[:MAX_GENRES]


# ------------------------------------------------------------------ the web requests

def _ssl_context() -> ssl.SSLContext:
    """python.org builds on macOS ship without CA certs; use certifi's bundle when present."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _get(params: dict) -> dict:
    url = API + "?" + urllib.parse.urlencode({**params, "format": "json", "formatversion": "2"})
    with _lock:
        time.sleep(0.5)   # be gentle: a lookup is 3 to 5 requests
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20, context=_ssl_context()) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError("Wikipedia asks to slow down (too many requests). Try again in a minute." if e.code == 429 else f"Wikipedia answered HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Could not reach Wikipedia ({e.reason})") from None


def _search(query: str, fetch) -> list[str]:
    j = fetch({"action": "query", "list": "search", "srsearch": query, "srlimit": "5", "srprop": ""})
    return [x["title"] for x in j.get("query", {}).get("search", [])]


def _wikitexts(titles: list[str], fetch) -> dict[str, str]:
    if not titles:
        return {}
    j = fetch({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main", "titles": "|".join(titles), "redirects": "1"})
    out = {}
    for p in j.get("query", {}).get("pages", []):
        revs = p.get("revisions") or []
        if revs:
            out[p["title"]] = revs[0].get("slots", {}).get("main", {}).get("content", "")
    return out


def _page_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))


def find_song(artist: str, title: str, fetch=_get) -> dict | None:
    a, t = clean_artist(artist), clean_title(title)
    if not t:
        return None
    pages = _wikitexts(_search(f'"{t}" {a} song', fetch), fetch)
    tk, ak = genre_clean.key(t), genre_clean.key(a)
    for page, text in pages.items():
        box = infobox_params(text, ("song", "single"))
        if box is None or tk not in genre_clean.key(page) and tk not in genre_clean.key(box.get("name", "")):
            continue
        if ak and ak not in genre_clean.key(text[:6000]):   # the artist must be named in the lead or infobox
            continue
        return {"page": page, "url": _page_url(page), "genres": parse_genres(box.get("genre", ""))}
    return None


def find_artist(artist: str, fetch=_get) -> dict | None:
    a = clean_artist(artist)
    if not a:
        return None
    titles = list(dict.fromkeys(_search(f"{a} (musician)", fetch)[:3] + _search(f"{a} band singer producer", fetch)[:3]))
    pages = _wikitexts(titles, fetch)
    ak = genre_clean.key(a)
    for page, text in pages.items():
        box = infobox_params(text, ("musical artist",))
        if box is None or ak not in genre_clean.key(page) and ak not in genre_clean.key(box.get("name", "")):
            continue
        return {"page": page, "url": _page_url(page), "genres": parse_genres(box.get("genre", ""))}
    return None


def lookup(artist: str, title: str, fetch=_get) -> dict:
    """{'source': 'song'|'artist'|None, 'page', 'url', 'genres', 'song_page'}: the song's genres, else the artist's."""
    key = f"{artist}|{title}".lower()
    if key in _cache and fetch is _get:
        return _cache[key]
    song = find_song(artist, title, fetch)
    res = {"source": None, "page": "", "url": "", "genres": [], "song_page": song["page"] if song else ""}
    if song and song["genres"]:
        res.update(source="song", page=song["page"], url=song["url"], genres=song["genres"])
    else:
        art = find_artist(artist, fetch)
        if art and art["genres"]:
            res.update(source="artist", page=art["page"], url=art["url"], genres=art["genres"])
    res["search_url"] = "https://en.wikipedia.org/w/index.php?search=" + urllib.parse.quote(f"{clean_title(title)} {clean_artist(artist)}")
    if fetch is _get:
        _cache[key] = res
    return res
