"""Gig database: play histories grouped per event, with every track looked up in the Music library.

Everything is kept in gigs.sqlite next to the code. What the sources delivered (histories, plays, calendar
events) is stored as it is; what you decide (which gig, splits, track matches) is stored separately, so
reading the sources again never undoes your decisions. Nothing here writes to Rekordbox, Music or your files.

Times are local, as 'YYYY-MM-DDTHH:MM:SS'.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import playlist_tool
import track_match

ROOT = Path(__file__).resolve().parent
MIN_TRACKS = 20                         # fewer (after merging the parts) is not offered as a gig
MIN_TRAKTOR = 21                        # old Traktor sessions count only with more than 20 tracks
MERGE_GAP = timedelta(hours=1)          # parts closer than this belong together (crash, restart)
SPLIT_GAP = timedelta(hours=3)          # a longer pause inside one history starts another session
KEEP_BACKUPS = 30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS histories(id TEXT PRIMARY KEY, source TEXT, name TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS plays(history_id TEXT, pos INTEGER, at TEXT, artist TEXT, title TEXT, seconds INTEGER,
                                 path TEXT, added TEXT, key TEXT, PRIMARY KEY(history_id, pos));
CREATE TABLE IF NOT EXISTS events(uid TEXT PRIMARY KEY, calendar TEXT, title TEXT, start TEXT, "end" TEXT,
                                  location TEXT, allday INTEGER, gone INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS gigs(id INTEGER PRIMARY KEY AUTOINCREMENT, event_uid TEXT, title TEXT, date TEXT, location TEXT);
CREATE TABLE IF NOT EXISTS assign(seg TEXT PRIMARY KEY, gig_id INTEGER, state TEXT);
CREATE TABLE IF NOT EXISTS splits(history_id TEXT, pos INTEGER, PRIMARY KEY(history_id, pos));
CREATE TABLE IF NOT EXISTS matches(key TEXT PRIMARY KEY, status TEXT, music_id TEXT, by_user INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS library(id TEXT PRIMARY KEY, name TEXT, artist TEXT, seconds INTEGER);
CREATE TABLE IF NOT EXISTS streamnames(path TEXT PRIMARY KEY, artist TEXT, title TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def db_path() -> Path:
    return Path(os.environ.get("DJ_TOOLS_GIGS_DB") or ROOT / "gigs.sqlite")


def connect(path: Path | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or db_path(), timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(_SCHEMA)
    return con


def backup(con: sqlite3.Connection, path: Path | None = None, min_age: float = 0) -> None:
    """Copy the database to gig_backups/ (the newest KEEP_BACKUPS stay). Skipped if a copy is younger than min_age s."""
    con.commit()   # a copy of a connection with an unsaved change would wait forever
    path = Path(path or db_path())
    folder = path.parent / "gig_backups"
    folder.mkdir(exist_ok=True)
    old = sorted(folder.glob("gigs-*.sqlite"))
    if old and time.time() - old[-1].stat().st_mtime < min_age:
        return
    dst = sqlite3.connect(folder / f"gigs-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite")
    with dst:
        con.backup(dst)
    dst.close()
    for f in sorted(folder.glob("gigs-*.sqlite"))[:-KEEP_BACKUPS]:
        f.unlink()


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


_TAGS = re.compile(r"[\(\[]\s*(?:\d{3}\s*k(?:b|bps)?|hq|free (?:dl|download))\s*[\)\]]", re.I)


def clean(artist: str, title: str) -> tuple[str, str]:
    """What matching looks at: without bitrate tags and the like, and 'Artist - Title' taken apart when a
    file carries no artist tag. Remix, edit and version names stay."""
    title = _TAGS.sub(" ", title or "").strip()
    if not (artist or "").strip() and " - " in title:
        artist, title = title.split(" - ", 1)
    return artist or "", title


def track_key(artist: str, title: str) -> str:
    artist, title = clean(artist, title)
    a, t = track_match.norm(artist), track_match.norm(title)
    if not t:   # non-latin or bracket-only titles: norm() leaves nothing
        a, t = " ".join((artist or "").casefold().split()), " ".join((title or "").casefold().split())
    return f"{a}|{t}"


# ---------- taking in the sources ----------

def store_histories(con, histories: list[dict]) -> int:
    """histories: [{id, source, name, created, plays: [{pos, at, artist, title, seconds, path, added}]}].
    Returns how many were new. A history that vanished from its source stays in the database."""
    names = {r["path"]: (r["artist"], r["title"]) for r in con.execute("SELECT * FROM streamnames")}
    have = {r["id"] for r in con.execute("SELECT id FROM histories")}
    new = 0
    for h in histories:
        if not h["plays"]:
            continue
        new += h["id"] not in have
        con.execute("INSERT OR REPLACE INTO histories VALUES (?,?,?,?)", (h["id"], h["source"], h["name"], h["created"]))
        con.execute("DELETE FROM plays WHERE history_id=?", (h["id"],))
        for p in h["plays"]:
            artist, title = names.get(p.get("path") or "", (p.get("artist") or "", p.get("title") or ""))
            con.execute("INSERT OR REPLACE INTO plays VALUES (?,?,?,?,?,?,?,?,?)",
                        (h["id"], p["pos"], p.get("at") or "", artist, title, int(p.get("seconds") or 0),
                         p.get("path") or "", p.get("added") or "", track_key(artist, title)))
    return new


def store_events(con, events: list[dict], calendars: list[str]) -> None:
    """Replace what is known about the chosen calendars; events that disappeared are only marked (gigs keep them)."""
    for c in calendars:
        con.execute("UPDATE events SET gone=1 WHERE calendar=?", (c,))
    for e in events:
        con.execute('INSERT OR REPLACE INTO events(uid, calendar, title, start, "end", location, allday, gone) VALUES (?,?,?,?,?,?,?,0)',
                    (e["uid"], e["calendar"], e["title"], e["start"], e["end"], e.get("location") or "", int(bool(e.get("allday")))))
    for g in con.execute("SELECT g.id, e.title, e.start, e.location FROM gigs g JOIN events e ON e.uid=g.event_uid").fetchall():
        con.execute("UPDATE gigs SET title=?, date=?, location=? WHERE id=?", (g["title"], g["start"][:10], g["location"], g["id"]))


def store_library(con, tracks: list[dict]) -> None:
    con.execute("DELETE FROM library")
    con.executemany("INSERT OR REPLACE INTO library VALUES (?,?,?,?)",
                    [(t["id"], t["name"], t["artist"], int(t.get("seconds") or 0)) for t in tracks])


# ---------- sessions ----------

def segments(con) -> list[dict]:
    """Histories cut into sessions. kind: 'live' (real play times), 'usb' (only the time it was imported into
    Rekordbox is known) or 'manual' (a pasted tracklist)."""
    hist = {r["id"]: dict(r) for r in con.execute("SELECT * FROM histories")}
    plays: dict[str, list] = {}
    for r in con.execute("SELECT history_id, pos, at, added, path FROM plays ORDER BY history_id, pos"):
        plays.setdefault(r["history_id"], []).append(dict(r))
    cuts = {(r["history_id"], r["pos"]) for r in con.execute("SELECT * FROM splits")}
    usb, imports = set(), []
    for hid, ps in plays.items():
        times = [_dt(p["at"]) for p in ps if p["at"]]
        if hist[hid]["source"] == "rekordbox" and len(times) > 1 and (max(times) - min(times)).total_seconds() / (len(times) - 1) < 10:
            usb.add(hid)
            imports.append(min(times))
    out = []
    for hid, ps in plays.items():
        h = hist[hid]
        kind = "manual" if h["source"] == "manual" else "usb" if hid in usb else "live"
        if kind == "live" and len(ps) == 1 and ps[0]["at"] and any(abs((_dt(ps[0]["at"]) - t).total_seconds()) < 120 for t in imports):
            kind = "usb"
        parts, last = [[]], None
        for p in ps:
            t = _dt(p["at"]) if p["at"] and kind == "live" else None
            if parts[-1] and ((hid, p["pos"]) in cuts or (t and last and t - last >= SPLIT_GAP)):
                parts.append([])
            parts[-1].append(p)
            last = t or last
        for part in parts:
            times = [p["at"] for p in part if p["at"]]
            added = sorted(p["added"][:10] for p in part if p["added"])
            out.append({"id": f"{hid}:{part[0]['pos']}", "history_id": hid, "name": h["name"], "kind": kind, "source": h["source"],
                        "first": part[0]["pos"], "last": part[-1]["pos"], "n": len(part), "created": h["created"],
                        "start": min(times) if times and kind == "live" else "",
                        "end": max(times) if times and kind == "live" else "",
                        "imported": min(times) if times and kind == "usb" else h["created"],
                        # a gig cannot be older than its tracks; the newest one is left out in case it was re-added later
                        "bound": (added[-2] if len(added) >= MIN_TRACKS else added[-1]) if added else ""})
    return sorted(out, key=lambda s: (s["start"] or s["imported"], s["id"]))


def _enough(parts: list[dict]) -> bool:
    need = MIN_TRAKTOR if all(s["source"] == "traktor" for s in parts) else MIN_TRACKS
    return sum(s["n"] for s in parts) >= need


def _assignments(con) -> dict[str, dict]:
    return {r["seg"]: dict(r) for r in con.execute("SELECT * FROM assign")}


def _chain(segs: list[dict], separate: set) -> list[list[dict]]:
    """Group live segments that follow each other within MERGE_GAP; anything else stays alone."""
    out: list[list[dict]] = []
    open_block = None
    for s in segs:
        alone = s["kind"] != "live" or s["id"] in separate
        if not alone and open_block and _dt(s["start"]) - _dt(max(x["end"] for x in open_block)) < MERGE_GAP:
            open_block.append(s)
        else:
            out.append([s])
            if not alone:
                open_block = out[-1]
    return out


def _overlap(start: datetime, end: datetime, ev: dict) -> float:
    """Seconds a session overlaps an event (with an hour of slack on both sides); 0 = not at all."""
    if ev["allday"]:
        day = _dt(ev["start"][:10] + "T10:00:00")
        last = _dt(ev["end"][:10] + "T10:00:00") + timedelta(days=1)
        return max((end - start).total_seconds(), 1.0) if day <= start < max(last, day + timedelta(days=1)) else 0.0
    es, ee = _dt(ev["start"]) - MERGE_GAP, _dt(ev["end"]) + MERGE_GAP
    shared = (min(end, ee) - max(start, es)).total_seconds()
    length = (end - start).total_seconds()
    return max(shared, 1.0) if shared >= 0 and (shared >= 1800 or shared >= length / 2) else 0.0


def _events(con) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM events WHERE gone=0 ORDER BY start")]


def _gig_for_event(con, ev: dict) -> int:
    r = con.execute("SELECT id FROM gigs WHERE event_uid=?", (ev["uid"],)).fetchone()
    if r:
        return r["id"]
    return con.execute("INSERT INTO gigs(event_uid, title, date, location) VALUES (?,?,?,?)",
                       (ev["uid"], ev["title"], ev["start"][:10], ev["location"])).lastrowid


def _put(con, seg: str, gig_id: int | None, state: str) -> None:
    con.execute("INSERT OR REPLACE INTO assign VALUES (?,?,?)", (seg, gig_id, state))


def autolink(con) -> int:
    """Link sessions whose real play times fit a calendar event, and later parts of a gig already linked.
    Sessions you removed from a gig are left alone. Returns how many sessions were linked."""
    segs = segments(con)
    done = _assignments(con)
    separate = {k for k, a in done.items() if a["state"] == "unlinked"}
    linked = [(s, done[s["id"]]["gig_id"]) for s in segs
              if s["kind"] == "live" and s["id"] in done and done[s["id"]]["state"] == "gig"]
    events = _events(con)
    per_event: dict[str, list] = {}
    n = 0
    for block in _chain([s for s in segs if s["kind"] == "live" and s["id"] not in done], separate):
        start, end = _dt(block[0]["start"]), _dt(max(s["end"] for s in block))
        near = next((g for s, g in linked
                     if _dt(s["start"]) - end < MERGE_GAP and start - _dt(s["end"]) < MERGE_GAP), None)
        if near:
            for s in block:
                _put(con, s["id"], near, "gig"); n += 1
            continue
        best = max(events, key=lambda e: _overlap(start, end, e), default=None)
        if best and _overlap(start, end, best):
            per_event.setdefault(best["uid"], []).extend(block)
    by_uid = {e["uid"]: e for e in events}
    for uid, parts in per_event.items():
        already = con.execute("SELECT 1 FROM assign a JOIN gigs g ON g.id=a.gig_id WHERE g.event_uid=?", (uid,)).fetchone()
        if already or _enough(parts):
            gig = _gig_for_event(con, by_uid[uid])
            for s in parts:
                _put(con, s["id"], gig, "gig"); n += 1
    _drop_empty_gigs(con)
    return n


def _drop_empty_gigs(con) -> None:
    con.execute("DELETE FROM gigs WHERE id NOT IN (SELECT gig_id FROM assign WHERE state='gig' AND gig_id IS NOT NULL)")


def candidates(block: list[dict], events: list[dict], used: set, limit: int = 8) -> list[dict]:
    """Events that could belong to an unlinked block, the likeliest first."""
    first = block[0]
    if first["kind"] == "live":
        day = _dt(first["start"]).date()
        near = [e for e in events if abs((_dt(e["start"]).date() - day).days) <= 2]
        near.sort(key=lambda e: (e["uid"] in used, abs((_dt(e["start"]) - _dt(first["start"])).total_seconds())))
        return near[:limit]
    until = first["imported"]
    past = [e for e in events if e["start"] <= until]
    bound = max((s["bound"] for s in block), default="")
    if bound:
        since = (_dt(bound + "T00:00:00") - timedelta(days=1)).isoformat()
        past = [e for e in past if e["start"] >= since] or past
    past.sort(key=lambda e: e["start"], reverse=True)
    past.sort(key=lambda e: e["uid"] in used)   # events without a history first
    return past[:limit]


# ---------- your decisions ----------

def assign(con, segs: list[str], event: str = "", title: str = "", date: str = "") -> int:
    """Put sessions on a calendar event, or on a gig you name yourself (title and date)."""
    known = {s["id"] for s in segments(con)}
    if not segs or not set(segs) <= known:
        raise ValueError("That session is not there any more; reload the page.")
    if event:
        ev = con.execute("SELECT * FROM events WHERE uid=?", (event,)).fetchone()
        if not ev:
            raise ValueError("That calendar event is not there any more.")
        gig = _gig_for_event(con, dict(ev))
    else:
        title = (title or "").strip()[:200]
        try:
            date = datetime.strptime((date or "").strip(), "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise ValueError("Give the gig a date.") from None
        if not title:
            raise ValueError("Give the gig a name.")
        gig = con.execute("INSERT INTO gigs(event_uid, title, date, location) VALUES ('',?,?,'')", (title, date)).lastrowid
    for s in segs:
        _put(con, s, gig, "gig")
    _drop_empty_gigs(con)
    return gig


def set_state(con, segs: list[str], state: str) -> None:
    """'ignored' = not a gig; 'unlinked' = take out of its gig and keep apart; 'open' = undo either."""
    if state not in ("ignored", "unlinked", "open"):
        raise ValueError("unknown state")
    for s in segs:
        if state == "open":
            con.execute("DELETE FROM assign WHERE seg=?", (s,))
        else:
            _put(con, s, None, state)
    _drop_empty_gigs(con)


def split(con, history_id: str, pos: int, on: bool = True) -> None:
    """Start a new session at this track (or join it back). The new part stays on the same gig as before."""
    segs = [s for s in segments(con) if s["history_id"] == history_id]
    if on:
        hit = next((s for s in segs if s["first"] < pos <= s["last"]), None)
        if not hit:
            raise ValueError("A session cannot be split there.")
        con.execute("INSERT OR IGNORE INTO splits VALUES (?,?)", (history_id, pos))
        a = _assignments(con).get(hit["id"])
        if a:
            _put(con, f"{history_id}:{pos}", a["gig_id"], a["state"])
    else:
        con.execute("DELETE FROM splits WHERE history_id=? AND pos=?", (history_id, pos))
        con.execute("DELETE FROM assign WHERE seg=?", (f"{history_id}:{pos}",))
        _drop_empty_gigs(con)


def parse_tracklist(text: str) -> list[dict]:
    """'Artist - Title' lines, or a Rekordbox / iTunes TXT export (tab-separated, with a header row)."""
    lines = [l for l in (text or "").lstrip("\ufeff").splitlines() if l.strip()]
    if lines and "\t" in lines[0]:
        head = [c.strip().lower() for c in lines[0].split("\t")]
        ai = next((i for i, c in enumerate(head) if c in ("artist", "interpret")), None)
        ti = next((i for i, c in enumerate(head) if c in ("track title", "name", "title", "titel")), None)
        if ai is not None and ti is not None:
            rows = [l.split("\t") for l in lines[1:]]
            return [{"artist": r[ai].strip(), "title": r[ti].strip()} for r in rows if len(r) > max(ai, ti) and r[ti].strip()]
    return playlist_tool.parse_text(text)


def add_tracklist(con, text: str, event: str = "", title: str = "", date: str = "") -> dict:
    """A pasted tracklist ('Artist - Title' per line) becomes a gig, or part of one."""
    tracks = parse_tracklist(text)
    if not tracks:
        raise ValueError("No tracks found. Write one per line as 'Artist - Title'.")
    hid = "manual-" + uuid.uuid4().hex
    now = datetime.now().replace(microsecond=0).isoformat()
    store_histories(con, [{"id": hid, "source": "manual", "name": "Pasted tracklist", "created": now,
                           "plays": [{"pos": i + 1, **t} for i, t in enumerate(tracks)]}])
    gig = assign(con, [f"{hid}:1"], event, title, date)
    match_tracks(con)
    return {"gig": gig, "count": len(tracks)}


def delete_tracklist(con, history_id: str) -> None:
    r = con.execute("SELECT source FROM histories WHERE id=?", (history_id,)).fetchone()
    if not r or r["source"] != "manual":
        raise ValueError("Only pasted tracklists can be deleted.")
    con.execute("DELETE FROM plays WHERE history_id=?", (history_id,))
    con.execute("DELETE FROM histories WHERE id=?", (history_id,))
    con.execute("DELETE FROM assign WHERE seg LIKE ?", (history_id + ":%",))
    _drop_empty_gigs(con)


# ---------- tracks against the Music library ----------

def _library(con) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM library")]


def _tracks(con) -> list[dict]:
    """One row per different track that was ever played."""
    return [dict(r) for r in con.execute(
        "SELECT key, MAX(artist) artist, MAX(title) title, MAX(seconds) seconds, COUNT(*) plays FROM plays GROUP BY key")]


def rekey(con) -> None:
    """Keys follow the matching rules, so bring stored ones up to date; your picks move with them."""
    for r in con.execute("SELECT DISTINCT artist, title, key FROM plays").fetchall():
        key = track_key(r["artist"], r["title"])
        if key != r["key"]:
            con.execute("UPDATE plays SET key=? WHERE artist=? AND title=?", (key, r["artist"], r["title"]))
            con.execute("UPDATE OR IGNORE matches SET key=? WHERE key=? AND by_user=1", (key, r["key"]))


def match_tracks(con) -> None:
    """exact (same artist and title) -> close (same track, spelled a bit differently; never another remix or edit)
    -> missing. What you picked yourself is kept, unless that track left the library."""
    rekey(con)
    lib = _library(con)
    if not lib:
        return
    ids = {t["id"] for t in lib}
    exact: dict[str, list] = {}
    for t in lib:
        exact.setdefault(track_key(t["artist"], t["name"]), []).append(t)
    index = track_match.LibraryIndex(lib)
    mine = {r["key"]: dict(r) for r in con.execute("SELECT * FROM matches WHERE by_user=1")}
    con.execute("DELETE FROM matches WHERE by_user=0")
    for t in _tracks(con):
        u = mine.get(t["key"])
        if u:
            if u["status"] == "absent" or u["music_id"] in ids:
                continue
            con.execute("DELETE FROM matches WHERE key=?", (t["key"],))
        status, mid = "missing", ""
        if t["title"].startswith("$A7:"):
            status = "streaming"
        elif t["key"] in exact:
            best = min(exact[t["key"]], key=lambda x: abs(x["seconds"] - t["seconds"]))
            status, mid = "exact", best["id"]
        else:
            artist, title = clean(t["artist"], t["title"])
            hit = index.find({"artist": artist, "title": title, "seconds": t["seconds"]}, 1)
            if hit:
                status, mid = "close", hit[0]["id"]
        con.execute("INSERT OR REPLACE INTO matches VALUES (?,?,?,0)", (t["key"], status, mid))


def set_match(con, key: str, music_id: str = "", how: str = "") -> None:
    """how: '' = use music_id, 'absent' = not in my library, 'reset' = back to automatic."""
    if how == "reset":
        con.execute("DELETE FROM matches WHERE key=?", (key,))
        match_tracks(con)
    elif how == "absent":
        con.execute("INSERT OR REPLACE INTO matches VALUES (?,'absent','',1)", (key,))
    else:
        if not con.execute("SELECT 1 FROM library WHERE id=?", (music_id,)).fetchone():
            raise ValueError("That track is not in the library any more.")
        con.execute("INSERT OR REPLACE INTO matches VALUES (?,'user',?,1)", (key, music_id))


def suggestions(index: track_match.LibraryIndex, track: dict, limit: int = 3) -> list[dict]:
    """The closest library tracks for a missing one, other versions included."""
    artist, title = clean(track["artist"], track["title"])
    track = {**track, "artist": artist, "title": title}
    cand: set[int] = set()
    words = sorted(track_match._words(track["title"]), key=lambda w: len(index.by_word.get(w, ())))
    for w in words[:3]:
        cand.update(index.by_word.get(w, ())[:500])
    mine = {"title": track["title"], "artist": track["artist"], "seconds": track["seconds"]}
    scored = [(track_match.score(mine, {"name": index.tracks[i]["name"], "artists": [index.tracks[i]["artist"]],
                                        "seconds": index.tracks[i]["seconds"]}), i) for i in cand]
    return [{**index.tracks[i], "score": s} for s, i in sorted(scored, reverse=True)[:limit] if s >= 0.45]


def search_library(con, q: str, limit: int = 20) -> list[dict]:
    words = [w for w in (q or "").split() if w][:6]
    if not words:
        return []
    where = " AND ".join("(artist || ' ' || name) LIKE ? ESCAPE '\\'" for _ in words)
    args = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in words]
    return [dict(r) for r in con.execute(f"SELECT * FROM library WHERE {where} ORDER BY artist, name LIMIT ?", (*args, limit))]


# ---------- what was played where ----------

def _gig_plays(con) -> list[dict]:
    """Every play of every linked gig: newest gig first, in play order within a gig."""
    segs = {s["id"]: s for s in segments(con)}
    parts: dict[int, list] = {}
    for seg, a in _assignments(con).items():
        if a["state"] == "gig" and seg in segs:
            parts.setdefault(a["gig_id"], []).append(segs[seg])
    out = []
    for g in con.execute("SELECT * FROM gigs ORDER BY date DESC, id DESC").fetchall():
        for s in sorted(parts.get(g["id"], []), key=lambda s: (s["start"] or s["imported"], s["first"])):
            rows = con.execute("""SELECT p.artist, p.title, p.key, m.status, l.id lib_id, l.artist lib_artist, l.name lib_title
                                  FROM plays p LEFT JOIN matches m ON m.key=p.key LEFT JOIN library l ON l.id=m.music_id
                                  WHERE p.history_id=? AND p.pos BETWEEN ? AND ? ORDER BY p.pos""",
                               (s["history_id"], s["first"], s["last"])).fetchall()
            out += [{**dict(r), "gig": g["id"], "date": g["date"], "gig_title": g["title"], "place": g["location"] or ""}
                    for r in rows]
    return out


def _collect(plays: list[dict]) -> dict:
    """One entry per track (the library track where there is one, so spellings count together), with its gigs."""
    out: dict[str, dict] = {}
    for p in plays:
        key = p["lib_id"] or p["key"]
        t = out.get(key)
        if not t:
            unreadable = p["status"] == "streaming"
            t = out[key] = {"artist": "" if unreadable else p["lib_artist"] or p["artist"],
                            "title": "(streaming track)" if unreadable else p["lib_title"] or p["title"],
                            "lib_id": p["lib_id"] or "", "gigs": {}}
        t["gigs"][p["gig"]] = {"id": p["gig"], "date": p["date"], "title": p["gig_title"]}
    return out


def played(con, q: str = "", gig: str = "", limit: int = 200) -> dict:
    """Tracks by the number of gigs they were played at. q filters artist / title, gig filters the gigs
    by name or place (e.g. 'hochzeit')."""
    words, where = q.lower().split(), gig.lower().strip()
    plays = [p for p in _gig_plays(con) if where in f"{p['gig_title']} {p['place']} {p['date']}".lower()]
    tracks = [t for t in _collect(plays).values() if all(w in f"{t['artist']} {t['title']}".lower() for w in words)]
    tracks.sort(key=lambda t: (-len(t["gigs"]), t["artist"].lower(), t["title"].lower()))
    return {"total": len(tracks), "gigs": len({p["gig"] for p in plays}),
            "tracks": [{**t, "gigs": list(t["gigs"].values())} for t in tracks[:limit]]}


def playlist_plan(con, gig_ids: list[int], at_least: int = 1) -> dict:
    """The library tracks of these gigs: one gig in play order, several with the most played first."""
    wanted = set(gig_ids)
    tracks = list(_collect([p for p in _gig_plays(con) if p["gig"] in wanted]).values())
    tracks = [t for t in tracks if len(t["gigs"]) >= max(at_least, 1)]
    if len(wanted) > 1:
        tracks.sort(key=lambda t: -len(t["gigs"]))
    return {"tracks": [{"id": t["lib_id"], "artist": t["artist"], "title": t["title"], "gigs": len(t["gigs"])}
                       for t in tracks if t["lib_id"]],
            "left_out": [f"{t['artist']} - {t['title']}".strip(" -") for t in tracks if not t["lib_id"]]}


# ---------- what the page shows ----------

def tracklist(con, segs: list[str]) -> list[dict]:
    """The tracks of these sessions, in order, with what they matched."""
    found = {s["id"]: s for s in segments(con)}
    out = []
    for s in sorted((found[i] for i in segs if i in found), key=lambda s: (s["start"] or s["imported"], s["first"])):
        rows = con.execute("""SELECT p.pos, p.at, p.artist, p.title, p.key, m.status, l.artist lib_artist, l.name lib_title
                              FROM plays p LEFT JOIN matches m ON m.key=p.key LEFT JOIN library l ON l.id=m.music_id
                              WHERE p.history_id=? AND p.pos BETWEEN ? AND ? ORDER BY p.pos""",
                           (s["history_id"], s["first"], s["last"])).fetchall()
        out.append({**s, "tracks": [{**dict(r), "status": r["status"] or "unchecked",
                                     "at": r["at"] if s["kind"] == "live" else ""} for r in rows]})
    return out


def overview(con) -> dict:
    segs = segments(con)
    done = _assignments(con)
    events = _events(con)
    by_seg = {s["id"]: s for s in segs}
    cut = {(r["history_id"], r["pos"]) for r in con.execute("SELECT * FROM splits")}

    def part(s):
        return {**s, "user_split": (s["history_id"], s["first"]) in cut}

    gigs = []
    for g in con.execute("SELECT * FROM gigs ORDER BY date DESC, id DESC").fetchall():
        parts = [by_seg[k] for k, a in done.items() if a["gig_id"] == g["id"] and a["state"] == "gig" and k in by_seg]
        if not parts:
            continue
        parts.sort(key=lambda s: (s["start"] or s["imported"], s["first"]))
        gigs.append({**dict(g), "parts": [part(s) for s in parts], "n": sum(s["n"] for s in parts)})
    used = {g["event_uid"] for g in gigs if g["event_uid"]}
    imports: dict[str, int] = {}
    for s in segs:
        if s["kind"] == "usb":
            imports[s["imported"][:16]] = imports.get(s["imported"][:16], 0) + 1

    separate = {k for k, a in done.items() if a["state"] == "unlinked"}
    free = [s for s in segs if s["id"] not in done or done[s["id"]]["state"] == "unlinked"]
    pending, small = [], []
    for block in _chain(free, separate):
        n = sum(s["n"] for s in block)
        item = {"segs": [s["id"] for s in block], "parts": [part(s) for s in block], "n": n, "kind": block[0]["kind"],
                "start": block[0]["start"], "end": max(s["end"] for s in block), "imported": block[0]["imported"],
                "together": imports.get(block[0]["imported"][:16], 1) if block[0]["kind"] == "usb" else 1,
                "removed": any(s["id"] in separate for s in block)}
        if _enough(block) or item["removed"]:
            item["candidates"] = [{**e, "used": e["uid"] in used} for e in candidates(block, events, used)]
            pending.append(item)
        elif n > 4 and any(s["source"] != "traktor" for s in block):
            small.append(item)
    pending.sort(key=lambda b: b["start"] or b["imported"], reverse=True)
    small.sort(key=lambda b: b["start"] or b["imported"], reverse=True)
    ignored = [part(by_seg[k]) for k, a in done.items() if a["state"] == "ignored" and k in by_seg]

    # missing tracks: only from sessions that are gigs or still offered as one
    wanted: dict[str, int] = {}
    for item in [p for g in gigs for p in g["parts"]] + [p for b in pending for p in b["parts"]]:
        for r in con.execute("SELECT key FROM plays WHERE history_id=? AND pos BETWEEN ? AND ?",
                             (item["history_id"], item["first"], item["last"])):
            wanted[r["key"]] = wanted.get(r["key"], 0) + 1
    state = {r["key"]: r["status"] for r in con.execute("SELECT key, status FROM matches")}
    index = track_match.LibraryIndex(_library(con))
    tracks = {t["key"]: t for t in _tracks(con)}
    missing, counts = [], {}
    for key, n in wanted.items():
        status = state.get(key, "unchecked")
        counts[status] = counts.get(status, 0) + 1
        if status in ("missing", "streaming"):
            t = tracks[key]
            missing.append({"key": key, "artist": t["artist"], "title": t["title"], "plays": n, "status": status,
                            "suggestions": suggestions(index, t) if status == "missing" else []})
    missing.sort(key=lambda m: (m["status"] != "missing", -m["plays"], m["artist"].lower()))
    return {"gigs": gigs, "pending": pending, "small": small, "ignored": ignored, "missing": missing,
            "counts": counts, "events": [{"uid": e["uid"], "title": e["title"], "start": e["start"]} for e in events],
            "library": len(index.tracks), "synced": _meta(con, "synced")}


def _meta(con, k: str) -> str:
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else ""


def set_meta(con, k: str, v: str) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))
