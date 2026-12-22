#!/usr/bin/env python3
"""Local web interface for the BPM, genre, year and tag-cleanup tools.

    python3 webui.py            # starts http://127.0.0.1:8765 and opens it in your browser

A plain .html file opened from disk cannot read or tag files, so this tiny server
(standard library only, bound to 127.0.0.1) serves the page and runs the same code
as the command-line tools. Flow: choose a playlist (iTunes TXT upload or a Rekordbox
playlist) -> preview (nothing is modified) -> adjust -> "Write changes" (backups first).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import artist_genres
import backup_cleanup
import convert_web
import queue_web
import genre_clean
import genre_suggest as genre_tool
import gigs_web
import history
import music_app
import playlist_suggest
import waveform
import wikipedia_genre
import rekordbox_bpm_sync as bpm_tool
import tag_cleanup as cleanup_tool
import quality_tool
import settings
import setup_web
import year_tool

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "web" / "index.html"
BACKUP_ROOT = ROOT / "backups"
CACHE = ROOT / ".genre_cache.sqlite"
CONTACT_FILE = ROOT / ".musicbrainz_contact"
MAX_UPLOAD = 20 * 1024 * 1024
MAX_GENRES = genre_tool.MAX_GENRES
JOBS: dict[str, "Job"] = {}
PAGE_SIZE = 100   # tracks read and analysed per page of a Music playlist
JOBS_LOCK = threading.Lock()
MUSIC_CACHE: dict = {}
COUNTS_FILE = ROOT / ".music_counts.json"   # playlist track counts, kept between runs (shown at once, refreshed in the background)


def _counts_cache() -> dict:
    if "counts" not in MUSIC_CACHE:
        try:
            MUSIC_CACHE["counts"] = {k: v for k, v in json.loads(COUNTS_FILE.read_text()).items() if isinstance(v, int)}
        except (OSError, ValueError, AttributeError):
            MUSIC_CACHE["counts"] = {}
    return MUSIC_CACHE["counts"]


def _save_counts() -> None:
    try:
        tmp = COUNTS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_counts_cache())); tmp.replace(COUNTS_FILE)
    except OSError:
        pass   # only a cache
SUGG_LOCK = threading.RLock()

# ---- saved copies of what is slow to read from Music ----
# Each is shown at once and checked again in the background; the page swaps in the fresh version as soon as it is there.
TREE_FILE = ROOT / ".music_tree.json"             # folders + playlists
PLAYLISTS_FILE = ROOT / ".music_playlists.json"   # playlist names
SUGG_FILE = ROOT / ".music_index.json"            # which genres you keep in which playlists
MEMBER_FILE = ROOT / ".music_membership.json"     # track id -> playlists holding it
TREE_LOCK, TREE_BG, FILE_LOCK = threading.Lock(), threading.Lock(), threading.Lock()


def _load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _save_json(path: Path, obj) -> None:
    try:
        with FILE_LOCK:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(obj)); tmp.replace(path)
    except OSError:
        pass   # only a cache


def refresh_tree() -> None:
    """Read the playlist folders from Music (about 20 s) and save them. A changed tree makes the genre index stale."""
    with TREE_LOCK:
        new = playlist_suggest.mark_allowed(music_app.playlist_tree())
        old = MUSIC_CACHE.get("tree")
        changed = old is None or old["playlists"] != new
        MUSIC_CACHE["tree"], MUSIC_CACHE["tree_fresh"] = {"playlists": new}, True
        _save_json(TREE_FILE, new)
    if changed and "sugg" in MUSIC_CACHE:
        with SUGG_LOCK:
            _sugg_start(MUSIC_CACHE["sugg"])


def tree_now() -> dict:
    """The tree to show: the saved copy at once (a background read then makes it fresh), or a blocking read the very first time."""
    if "tree" not in MUSIC_CACHE:
        saved = _load_json(TREE_FILE)
        if isinstance(saved, list) and saved:
            MUSIC_CACHE["tree"], MUSIC_CACHE["tree_fresh"] = {"playlists": saved}, False
        else:
            refresh_tree()
    if not MUSIC_CACHE.get("tree_fresh") and TREE_BG.acquire(blocking=False):
        def bg():
            try:
                refresh_tree()
            except BaseException:
                pass
            finally:
                TREE_BG.release()
        threading.Thread(target=bg, daemon=True).start()
    return {"playlists": MUSIC_CACHE["tree"]["playlists"], "fresh": bool(MUSIC_CACHE.get("tree_fresh"))}


def _sugg_start(st: dict) -> None:
    """Rebuild the genre index in the background (caller holds SUGG_LOCK). The old index stays usable until the new one is in."""
    if st.get("building"):
        return
    st["building"], st["fresh"] = True, False
    threading.Thread(target=build_suggest_index, args=(st,), daemon=True).start()


def build_suggest_index(st: dict) -> None:
    try:
        if not MUSIC_CACHE.get("tree_fresh"):
            refresh_tree()   # the playlists to learn from must be today's
        ids = [p["id"] for p in MUSIC_CACHE["tree"]["playlists"] if p.get("ok")]
        idx = playlist_suggest.build_index(music_app.playlist_genres(ids))
        st["index"], st["state"], st["error"], st["fresh"] = idx, "ready", "", True
        _save_json(SUGG_FILE, idx)
    except BaseException as e:   # SystemExit comes from music_app on failure
        st["error"] = str(getattr(e, "code", None) or e)[:300]
        if st.get("index") is None:
            st["state"] = "error"
    finally:
        st["building"] = False


def _member() -> dict:
    if "member" not in MUSIC_CACHE:
        d = _load_json(MEMBER_FILE)
        MUSIC_CACHE["member"] = d if isinstance(d, dict) else {}
    return MUSIC_CACHE["member"]


def _member_set(pid: str, ids: list | None) -> None:
    m = _member()
    m.pop(pid, None)
    if ids is not None:
        m[pid] = ids
    while len(m) > 30000:
        m.pop(next(iter(m)))
    if not MUSIC_CACHE.get("member_timer"):   # saved at most every few seconds
        MUSIC_CACHE["member_timer"] = True
        def save():
            MUSIC_CACHE["member_timer"] = False
            _save_json(MEMBER_FILE, dict(_member()))
        threading.Timer(3, save).start()


GENRE_ROWS: dict = {}  # last genre scan of the Music library (genre cleanup page)
GENRES_PAGE = ROOT / "web" / "genres.html"


def apply_settings() -> None:
    """Make a saved setup take effect without restarting the server."""
    bpm_tool.DEFAULT_DB = settings.rekordbox_db()
    convert_web.DEFAULT_FOLDER = settings.music_folder()


def contact() -> str:
    if os.environ.get("MB_CONTACT"):
        return os.environ["MB_CONTACT"]
    return settings.contact() or (CONTACT_FILE.read_text().strip() if CONTACT_FILE.is_file() else "")


_MEDIA: dict = {}


_YTAG: dict = {}


def year_tag(path) -> str:
    """The year currently in the file's tag (cached; rows_json() runs on every poll). '' if none."""
    if not path:
        return ""
    p = Path(path)
    try:
        key = (str(p), p.stat().st_mtime)
    except OSError:
        return ""
    if key not in _YTAG:
        try:
            _YTAG[key] = year_tool.read_year(p)[0] or ""
        except Exception:
            _YTAG[key] = ""
    return _YTAG[key]


def media_info(path) -> tuple[str, float | None, int]:
    """(file extension, playtime in seconds or None, MP3 bitrate in kbit/s or 0); cached because rows_json() runs on every poll."""
    if not path:
        return "", None, 0
    p = Path(path)
    ext = p.suffix.lower()
    try:
        key = (str(p), p.stat().st_mtime)
    except OSError:
        return ext, None, 0
    if key not in _MEDIA:
        secs, rate = None, 0
        try:
            import mutagen
            f = mutagen.File(str(p))
            if f is not None and f.info:
                secs = float(f.info.length)
                if ext == ".mp3":
                    rate = round(f.info.bitrate / 1000)
        except Exception:
            pass
        _MEDIA[key] = (ext, secs, rate)
    return _MEDIA[key]


class Job:
    def __init__(self, name: str, opts: dict):
        self.id = secrets.token_urlsafe(8)
        self.name = name
        self.want_bpm, self.want_genre = opts["bpm"], opts["genre"]
        self.want_year, self.want_cleanup = opts["year"], opts["cleanup"]
        self.overwrite = opts["overwrite"]
        self.want_quality = opts["quality"]
        self.src_total = self.src_loaded = 0   # Music source: tracks in the playlist / how many of them have been read so far
        self.src_playlist = None
        self.more_running, self.more_error = False, ""
        self.from_music = False      # entries came from the Music app: they carry a persistent ID (ratings, add to playlist)
        self.state = "running"       # running | ready | applying | done | error
        self.message = "Starting…"
        self.done = self.total = 0
        self.error = ""
        self.entries: list[dict] = []
        self.bpm_rows: list = []
        self.genre_rows: list = []
        self.year_rows: list = []
        self.clean_rows: list = []
        self.snaps: dict = {}   # path -> tag values at preview time (to refuse a write if they changed)
        self.stale: list[str] = []
        self.artists: dict = {}   # your own genre tags by artist (Music app), for suggestions
        self.backup_dir = ""
        self.quality: dict[int, dict] = {}   # row index -> cutoff result, filled in by a background thread
        self.q_done = self.q_total = 0
        self.q_running = False
        self.lock = threading.Lock()

    def progress(self, done: int, total: int, msg: str) -> None:
        self.done, self.total, self.message = done, total, msg

    # ---- serialisation ------------------------------------------------
    def to_json(self) -> dict:
        d = {"id": self.id, "state": self.state, "message": self.message, "done": self.done,
             "total": self.total, "error": self.error, "backup_dir": self.backup_dir, "stale": self.stale,
             "want": {"bpm": self.want_bpm, "genre": self.want_genre, "year": self.want_year, "cleanup": self.want_cleanup, "quality": self.want_quality, "length": True, "ytag": not self.want_year, "rating": self.from_music, "plist": self.from_music},
             "max_genres": MAX_GENRES, "src_total": self.src_total, "src_loaded": min(self.src_loaded, self.src_total),
             "more_running": self.more_running, "more_error": self.more_error, "page_size": PAGE_SIZE, "q_running": self.q_running, "q_done": self.q_done, "q_total": self.q_total}
        if self.state in ("ready", "applying", "done") or (self.state == "running" and self.entries):
            d["rows"] = self.rows_json()   # while running: the track list with a live status per analysis
        return d

    def row_path(self, index: int) -> str | None:
        """File path of one row (1-based), without building the whole table; None if there is no such row."""
        if not 1 <= index <= len(self.entries):
            return None
        i = index - 1
        known = (rows[i] for rows in (self.bpm_rows, self.genre_rows, self.year_rows, self.clean_rows) if i < len(rows))
        return next((x.path for x in known), None) or bpm_tool.resolve_location(self.entries[i].get("Location", ""))

    def rows_json(self) -> list[dict]:
        out = []
        for i, e in enumerate(self.entries):
            b = self.bpm_rows[i] if i < len(self.bpm_rows) else None      # the lists fill up while the analysis runs
            g = self.genre_rows[i] if i < len(self.genre_rows) else None
            y = self.year_rows[i] if i < len(self.year_rows) else None
            c = self.clean_rows[i] if i < len(self.clean_rows) else None
            src = b if (b and b.match == "matched") else (g or y or b)
            row = {"index": i + 1, "artist": (src.artist if src else e.get("Artist", "")),
                   "title": (src.title if src else e.get("Name", "")),
                   "path": self.row_path(i + 1)}
            # live analysis status per kind: "waiting" (not started) or "working" (being looked up now); absent when done
            wait = {}
            for kind, want, obj in (("bpm", self.want_bpm, b), ("genre", self.want_genre, g), ("year", self.want_year, y), ("cleanup", self.want_cleanup, c)):
                if want and self.state == "running" and (obj is None or (kind != "bpm" and obj.action == "")):
                    wait[kind] = "waiting" if obj is None else "working"
            row["wait"] = wait
            if self.from_music and e.get("PersistentID"):
                row["pid"], row["rating"], row["gtag"], row["btag"] = e["PersistentID"], e.get("Rating", 0), e.get("Genre", ""), e.get("Bpm", 0)
            row["added"] = e.get("Added", "")
            row["quality"] = self.quality.get(i + 1)
            row["ext"], row["seconds"], row["kbps"] = media_info(row["path"])
            if not self.want_year:   # no lookup: still show the year that is in the tag
                row["ytag"] = year_tag(row["path"])
            if b and self.want_bpm:
                row["bpm"] = {"match": b.match, "rb": b.bpm_text, "existing": b.existing,
                              "action": b.action, "detail": b.detail, "result": b.result}
            if g:
                pg = genre_tool.pretty_genre
                row["genre"] = {
                    "existing": g.existing, "action": g.action, "detail": g.detail, "result": g.result,
                    "editable": g.action in ("WRITE", "REVIEW", "NONE", "KEPT"),
                    "high": [{"genre": pg(s.genre), "votes": s.votes} for s in g.suggestions if s.confidence == "high"][:MAX_GENRES],
                    "medium": [{"genre": pg(s.genre), "votes": s.votes, "on": s in g.chosen} for s in g.candidates],
                    "lastfm": [{"genre": pg(n), "votes": c} for n, c in g.lastfm], "wiki": g.wiki,
                    "library": artist_genres.suggest(self.artists, g.artist, g.title, g.existing or ""),
                    "ignored": [f"{pg(s.genre)} ({s.votes})" for s in g.suggestions if s.confidence == "low"],
                    "written": g.override if g.result else ""}
            if y:
                row["year"] = {"existing": y.existing, "proposed": y.proposed, "source": y.source, "spotify": y.spotify,
                               "action": y.action, "detail": y.detail, "result": y.result}
            if c:
                row["cleanup"] = {"action": c.action, "detail": c.detail, "result": c.result,
                                  "changes": [{"field": f, "old": c.current.get(f, ""), "new": v[0], "reason": v[1]}
                                              for f, v in c.changes.items()]}
            out.append(row)
        return out


# --------------------------------------------------------------------------
# Background work
# --------------------------------------------------------------------------

def _analyse(job: Job, entries: list[dict], live: bool) -> tuple[list, list, list, list]:
    """BPM / genre / year / cleanup plans for these entries. live: results appear in the job's own lists as they
    arrive (the first page); otherwise they are returned and added to the job in one go (a "load more" page)."""
    n = len(entries)
    bpm, genre, year, clean = [], [], [], []
    if live:
        job.genre_rows, job.year_rows, job.clean_rows = genre, year, clean
    bpm_iter = None
    if job.want_bpm:
        job.progress(0, n, "Reading the Rekordbox library (from a temporary copy)…")
        args = SimpleNamespace(overwrite=job.overwrite, round=False)
        bpm_iter = bpm_tool.iter_plan(entries, args, lambda wanted: bpm_tool.load_from_master_db(bpm_tool.DEFAULT_DB, wanted))
        if live:
            job.bpm_rows = bpm   # filled one track at a time below
    mb = genre_tool.MusicBrainz(CACHE, contact()) if (job.want_genre or job.want_year) else None
    # track by track, top to bottom: the first rows are complete (and editable) as early as possible
    gseen, yseen, cseen = set(), set(), set()
    for k, e in enumerate(entries):
        path = bpm_tool.resolve_location(e.get("Location", ""))
        if path:
            job.snaps[path] = history.snapshot(path)   # before the lookups, so a change during them is seen too
        if bpm_iter:
            bpm.append(next(bpm_iter))   # the first call reads the Rekordbox library
        job.progress(k, n, f"{e.get('Artist', '')} - {e.get('Name', '')}")
        if job.want_genre:
            genre_tool.plan([e], mb, out=genre, base=k, seen=gseen)
        if job.want_year:
            year_tool.plan([e], bpm or None, mb, out=year, base=k, seen=yseen)
        if job.want_cleanup:
            cleanup_tool.plan([e], out=clean, base=k, seen=cseen)
    return bpm, genre, year, clean


def read_artists(job: Job) -> None:
    """Background: how you tagged each artist so far. Without the Music app there are simply no such suggestions."""
    try:
        job.artists = artist_genres.build(music_app.read_genres())
    except BaseException:   # SystemExit comes from music_app
        pass


def run_more(job: Job) -> None:
    """Background: read, analyse and append the next page of the playlist. The page appears all at once when it is ready."""
    try:
        job.more_running, job.more_error = True, ""
        job.progress(0, 0, "Reading the next tracks from the Music app…")
        items, total = music_app.read_page(job.src_playlist, job.src_loaded, PAGE_SIZE)
        job.src_total = total
        start = len(job.entries)
        bpm, genre, year, clean = _analyse(job, items, live=False)
        job.bpm_rows.extend(bpm); job.genre_rows.extend(genre); job.year_rows.extend(year); job.clean_rows.extend(clean)
        job.entries.extend(items)   # last: the page's rows only show once all their results are in place
        job.src_loaded += PAGE_SIZE
        if job.want_quality:
            run_quality(job, start)
    except SystemExit as e:
        job.more_error = str(e.code)
    except Exception as e:
        job.more_error = f"{type(e).__name__}: {e}"
    finally:
        job.more_running = False


def run_preview(job: Job, upload: bytes | None, playlist_id: str | None,
                music: dict | None = None) -> None:
    try:
        if music is not None:
            job.progress(0, 0, "Reading tracks from the Music app…")
            job.entries, job.src_total = music_app.read_page(music["playlist"], 0, music["limit"])
            job.src_loaded, job.src_playlist, job.from_music = music["limit"], music["playlist"], True
            if not job.entries:
                raise ValueError("no tracks with a file on this Mac match (check the playlist and the 'added' filter)")
        elif playlist_id:
            job.progress(0, 0, "Reading the Rekordbox playlist (from a temporary copy)…")
            job.entries = bpm_tool.rekordbox_playlist_entries(bpm_tool.DEFAULT_DB, playlist_id)
            if not job.entries:
                raise ValueError("this Rekordbox playlist is empty")
        else:
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "playlist.txt"
                p.write_bytes(upload or b"")
                _, job.entries = bpm_tool.parse_playlist(p)
        n = len(job.entries)
        reader = threading.Thread(target=read_artists, args=(job,), daemon=True) if job.want_genre else None
        if reader:
            reader.start()
        _analyse(job, job.entries, live=True)
        if reader:
            reader.join(60)
        job.progress(n, n, "Preview ready")
        job.state = "ready"
        if job.want_quality:
            threading.Thread(target=run_quality, args=(job,), daemon=True).start()
    except SystemExit as e:
        job.error, job.state = str(e.code), "error"
    except Exception as e:  # shown to the user, never silent
        job.error, job.state = f"{type(e).__name__}: {e}", "error"


def run_quality(job: Job, first: int = 0) -> None:
    """Background: measure each track's frequency cutoff (read-only) while the user reviews the preview."""
    try:
        paths = {}
        for i, e in enumerate(job.entries, 1):
            if i <= first:
                continue
            p = bpm_tool.resolve_location(e.get("Location", ""))
            if p and Path(p).is_file():
                paths[i] = p
        job.q_total, job.q_done, job.q_running = len(paths), 0, True
        for i, p in paths.items():
            job.quality[i] = quality_tool.cached_analyse(p)
            job.q_done += 1
    except Exception:
        pass
    finally:
        job.q_running = False


def _editable_mp3(path) -> bool:
    return bool(path) and Path(path).suffix.lower() == ".mp3" and Path(path).is_file()


def parse_selection(job: Job, sel: dict) -> dict:
    """Validate what the page sends; raise ValueError for anything not allowed."""
    ints = lambda v: {int(x) for x in v}
    out = {"bpm": set(), "year": set(), "genre": {}, "cleanup": {}, "bpm_set": {}, "year_set": {}, "backup": sel.get("backup") is True}
    n = len(job.entries)
    try:
        out["bpm"] = ints(sel.get("bpm", [])) if job.want_bpm else set()
        out["year"] = ints(sel.get("year", [])) if job.want_year else set()
        for k, names in (sel.get("genre", {}) if job.want_genre else {}).items():
            idx = int(k)
            if not 1 <= idx <= n:
                raise ValueError("bad row")
            row = job.genre_rows[idx - 1]
            if row.action not in ("WRITE", "REVIEW", "NONE", "KEPT"):
                raise ValueError(f"row {idx}: genre tag cannot be written")
            clean, seen = [], set()
            for nm in names:
                nm = re.sub(r"\s+", " ", str(nm)).strip()
                if not nm or len(nm) > 60 or re.search(r"[\x00-\x1f;]", nm):
                    raise ValueError(f"row {idx}: invalid genre name")
                if nm.casefold() not in seen:
                    seen.add(nm.casefold()); clean.append(nm)
            if len(clean) > MAX_GENRES:
                raise ValueError(f"row {idx}: at most {MAX_GENRES} genres per track")
            if clean:
                out["genre"][idx] = clean
        # manual edits of already-filled tags: {row: value}; "" clears a year
        for k, v in (sel.get("bpm_set", {}) if job.want_bpm else {}).items():
            idx = int(k)
            row = job.bpm_rows[idx - 1]
            if not _editable_mp3(row.path) or bpm_tool.parse_bpm(str(v)) is None:
                raise ValueError(f"row {idx}: BPM cannot be written")
            out["bpm_set"][idx] = str(v).strip()
        for k, v in (sel.get("year_set", {}) if job.want_year else {}).items():
            idx = int(k)
            row = job.year_rows[idx - 1]
            v = str(v).strip()
            if not _editable_mp3(row.path) or (v and not (re.fullmatch(r"\d{4}", v) and 1900 <= int(v) <= datetime.now().year + 1)):
                raise ValueError(f"row {idx}: year cannot be written")
            out["year_set"][idx] = int(v) if v else None
        for k, fields in (sel.get("cleanup", {}) if job.want_cleanup else {}).items():
            idx = int(k)
            row = job.clean_rows[idx - 1]
            fs = {f for f in fields if f in row.changes}
            if fs:
                out["cleanup"][idx] = fs
    except (TypeError, ValueError, IndexError, AttributeError) as e:
        raise ValueError(str(e) or "invalid selection") from e
    return out


_WRITES = (("clean_rows", "UPDATE"), ("bpm_rows", "UPDATE"), ("year_rows", "WRITE"), ("genre_rows", "WRITE"))


def _planned(job: Job) -> dict:
    """{path: {frame: [new texts] or None}} of everything this write is going to change."""
    out: dict[str, dict] = {}
    for attr, todo in _WRITES:
        for r in getattr(job, attr):
            if r.action != todo or not r.path:
                continue
            new = out.setdefault(r.path, {})
            if attr == "clean_rows":
                new.update({history.FRAMES[f]: [r.changes[f][0]] for f in r.selected})
            elif attr == "bpm_rows":
                new["TBPM"] = [r.bpm_text]
            elif attr == "year_rows":
                new["TDRC"] = None if r.proposed is None else [str(r.proposed)]
            else:
                new["TCON"] = [r.text]
    return out


def _skip_path(job: Job, path: str, why: str) -> None:
    for attr, todo in _WRITES:
        for r in getattr(job, attr):
            if r.path == path and r.action == todo:
                r.action, r.detail, r.result = "SKIP", why, f"FAILED: {why}"


def run_apply(job: Job, s: dict) -> None:
    try:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^\w.-]+", "_", Path(job.name).stem)[:40] or "playlist"
        base = BACKUP_ROOT / f"{safe}_{stamp}"
        job.backup_dir = str(base) if s["backup"] else ""   # backups only when "add backup" was ticked
        bk = lambda name: base / name if s["backup"] else None
        if job.want_bpm:
            for r in job.bpm_rows:
                if r.index in s["bpm_set"]:
                    r.bpm_text, r.action, r.detail = s["bpm_set"][r.index], "UPDATE", "edited by you"
                elif r.action == "UPDATE" and r.index not in s["bpm"]:
                    r.action, r.detail = "SKIP", "deselected"
        if job.want_year:
            for r in job.year_rows:
                if r.index in s["year_set"]:
                    r.proposed, r.action, r.detail = s["year_set"][r.index], "WRITE", "edited by you"
                elif r.action == "WRITE" and r.index not in s["year"]:
                    r.action, r.detail = "SKIP", "deselected"
        if job.want_genre:
            for r in job.genre_rows:
                if r.index in s["genre"] and ", ".join(s["genre"][r.index]) != (r.existing or ""):
                    r.override, r.action = ", ".join(s["genre"][r.index]), "WRITE"
                elif r.action == "WRITE":
                    r.action, r.detail = "SKIP", "deselected"
        if job.want_cleanup:
            for r in job.clean_rows:
                r.selected = s["cleanup"].get(r.index, set())
                if r.action == "UPDATE" and not r.selected:
                    r.action, r.detail = "SKIP", "deselected"
        planned = _planned(job)
        for path, new in list(planned.items()):
            if history.changed(job.snaps.get(path), path, new):
                del planned[path]
                _skip_path(job, path, "file changed since the preview")
                job.stale.append(Path(path).name)
        entry = history.begin(job.name, planned)
        steps = []
        if job.want_cleanup:
            steps.append(("Writing tag cleanup…", lambda: cleanup_tool.apply_writes(job.clean_rows, bk("cleanup"))))
        if job.want_bpm:
            steps.append(("Writing BPM tags…", lambda: bpm_tool.apply_writes(job.bpm_rows, bk("bpm"))))
        if job.want_year:
            steps.append(("Writing years…", lambda: year_tool.apply_writes(job.year_rows, bk("year"))))
        if job.want_genre:
            steps.append(("Writing genres…", lambda: genre_tool.apply_writes(job.genre_rows, bk("genre"))))
        try:
            for msg, fn in steps:
                job.message = msg
                fn()
        finally:
            history.finish(entry)
        job.message, job.state = "Done", "done"
    except Exception as e:
        job.error, job.state = f"{type(e).__name__}: {e}", "error"


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "DJTagTools"

    def log_message(self, fmt, *args):  # quiet
        pass

    # Only accept requests addressed to localhost, and (for POST) from our own page.
    def _allowed(self, post: bool) -> bool:
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        if post:
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return False
            if self.headers.get("X-DJ-Tools") != "1":
                return False
        return True

    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode())

    def do_GET(self):
        if not self._allowed(False):
            return self._json(403, {"error": "forbidden"})
        u = urlparse(self.path)
        if setup_web.handle_get(self, u, parse_qs(u.query)):
            return
        if u.path in ("/", "/bpm", "/index.html", "/convert", "/convert.html", "/genres", "/queue", "/tools", "/tools/genres", "/gigs") and not settings.is_configured():
            self.send_response(302)  # first run: go to the setup page
            self.send_header("Location", "/setup")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if convert_web.handle_get(self, u, parse_qs(u.query)):
            return
        if gigs_web.handle_get(self, u, parse_qs(u.query)):
            return
        if queue_web.handle_get(self, u, parse_qs(u.query)):
            return
        if u.path in ("/bpm", "/index.html"):
            return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/config":
            return self._json(200, {"db": str(bpm_tool.DEFAULT_DB), "db_exists": bpm_tool.DEFAULT_DB.is_file(),
                                    "contact_set": bool(contact()), "backup_root": str(BACKUP_ROOT)})
        if u.path == "/api/playlists":
            try:
                return self._json(200, {"playlists": bpm_tool.list_rekordbox_playlists(bpm_tool.DEFAULT_DB)})
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
            except Exception as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})
        if u.path in ("/leaveguard.js", "/genrebox.js", "/waveform.js", "/ui.js", "/player.js", "/drafts.js"):
            return self._send(200, (ROOT / "web" / u.path[1:]).read_bytes(), "text/javascript; charset=utf-8")
        if u.path == "/ui.css":
            return self._send(200, (ROOT / "web" / "ui.css").read_bytes(), "text/css; charset=utf-8")
        if u.path == "/api/genretool/names":  # genres used in the Music library (for the genre dropdowns); read once, then cached
            try:
                if "names" not in MUSIC_CACHE or parse_qs(u.query).get("refresh"):
                    MUSIC_CACHE["names"] = genre_clean.name_counts(music_app.read_genres())
                return self._json(200, {"genres": MUSIC_CACHE["names"]})
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
        if u.path in ("/genres", "/tools/genres"):
            return self._send(200, GENRES_PAGE.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/genretool/scan":  # reads every track's genre from Music; only runs when asked for
            try:
                GENRE_ROWS["rows"] = music_app.read_genres()
                try:
                    official = {genre_tool.pretty_genre(g) for g in genre_tool.MusicBrainz(CACHE, contact()).genre_names}
                except Exception:
                    official = None  # offline: skip the "official genre" hint
                return self._json(200, genre_clean.scan(GENRE_ROWS["rows"], official))
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
        if u.path == "/api/music/tree":  # folders + playlists: the saved copy at once ("fresh": false), the page asks again until it is fresh
            try:
                if parse_qs(u.query).get("refresh"):
                    refresh_tree()
                return self._json(200, tree_now())
            except Exception as e:
                return self._json(500, {"error": str(e)[:300]})
        if u.path == "/api/music/suggest-index":  # learns which genres you keep in which playlists; the saved index is usable at once, "fresh" says it is up to date
            with SUGG_LOCK:
                st = MUSIC_CACHE.get("sugg")
                if st is None:
                    saved = _load_json(SUGG_FILE)
                    ok = isinstance(saved, dict) and "pl" in saved and "lib" in saved
                    st = MUSIC_CACHE["sugg"] = {"state": "ready" if ok else "building", "index": saved if ok else None, "error": "", "fresh": False, "building": False}
                    _sugg_start(st)
                elif parse_qs(u.query).get("refresh"):
                    _sugg_start(st)
            return self._json(200, {"state": st["state"], "error": st["error"], "fresh": st["fresh"]})
        if u.path == "/api/wikipedia/genre":  # one click = one lookup; only the artist and title go to Wikipedia
            q = parse_qs(u.query)
            try:
                return self._json(200, wikipedia_genre.lookup(q.get("artist", [""])[0], q.get("title", [""])[0]))
            except Exception as e:
                return self._json(502, {"error": str(e)[:300]})
        if u.path == "/api/music/membership-cache":  # ?pids=a,b,c: what was read last time (shown at once, then read again)
            pids = [i for i in parse_qs(u.query).get("pids", [""])[0].split(",") if i]
            m = _member()
            return self._json(200, {"ids": {i: m[i] for i in pids if i in m}})
        if u.path == "/api/music/membership":  # which playlists already hold this track
            try:
                pid = parse_qs(u.query).get("track", [""])[0]
                ids = music_app.track_playlists(pid)
                _member_set(pid, ids)
                return self._json(200, {"ids": ids})
            except Exception as e:
                return self._json(500, {"error": str(e)[:300]})
        if u.path == "/api/music/playlists":  # cached: reading ~1500 playlists takes about half a minute
            q = parse_qs(u.query)
            try:
                if q.get("cached"):   # the names saved last time, no read from Music
                    saved = _load_json(PLAYLISTS_FILE)
                    return self._json(200, saved if isinstance(saved, dict) and "playlists" in saved else {"playlists": []})
                if q.get("refresh") or "music" not in MUSIC_CACHE:
                    MUSIC_CACHE["music"] = music_app.list_playlists()
                    _save_json(PLAYLISTS_FILE, MUSIC_CACHE["music"])
                return self._json(200, MUSIC_CACHE["music"])
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
        if u.path == "/api/music/counts":  # ?ids=a,b,c ("ALL" = whole library); cached, a few playlists per call
            q = parse_qs(u.query)
            ids = [i for i in q.get("ids", [""])[0].split(",") if i]
            cache = _counts_cache()
            if q.get("cached"):   # whatever was saved last time, no read from Music
                return self._json(200, {"counts": dict(cache)})
            try:
                todo = [("" if i == "ALL" else i) for i in ids if i not in cache and not (i == "ALL" and "ALL" in cache)]
                if q.get("refresh"):
                    todo = [("" if i == "ALL" else i) for i in ids]
                if todo:
                    for k, v in music_app.playlist_counts(todo).items():
                        if v is not None:
                            cache["ALL" if k == "" else k] = v
                    _save_counts()
                return self._json(200, {"counts": {i: cache.get(i) for i in ids}})
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
        if u.path == "/api/genres":  # official MusicBrainz genre names, for the "add genre" box
            try:
                names = sorted(genre_tool.pretty_genre(g) for g in genre_tool.MusicBrainz(CACHE, contact()).genre_names)
                return self._json(200, {"genres": names})
            except Exception:
                return self._json(200, {"genres": []})
        if u.path == "/api/audio":  # stream one of this job's own MP3s (with Range support for seeking)
            q = parse_qs(u.query)
            job = JOBS.get(q.get("id", [""])[0])
            try:
                idx = int(q.get("row", ["0"])[0])
                path = job.row_path(idx) if job else None
            except ValueError:
                path = None
            if not path or not path.lower().endswith(".mp3"):
                return self._json(404, {"error": "no audio"})
            return convert_web.send_audio(self, path)
        if u.path == "/api/waveform":  # peaks of one of this job's MP3s; computed on request, cached on disk
            q = parse_qs(u.query)
            job = JOBS.get(q.get("id", [""])[0])
            try:
                idx = int(q.get("row", ["0"])[0])
                path = job.row_path(idx) if job else None
            except ValueError:
                path = None
            if not path or not os.path.isfile(path):
                return self._json(404, {"error": "no audio"})
            try:
                return self._json(200, {"peaks": waveform.get(path)})
            except Exception as e:
                return self._json(500, {"error": str(e)[:200]})
        if u.path == "/api/history/last":
            return self._json(200, {"last": history.last()})
        if u.path == "/api/job":
            job = JOBS.get(parse_qs(u.query).get("id", [""])[0])
            return self._json(200, job.to_json()) if job else self._json(404, {"error": "unknown job"})
        self._json(404, {"error": "not found"})

    def _genretool(self, action: str, body: bytes) -> None:
        rows = GENRE_ROWS.get("rows")
        try:
            if action == "undo":
                files = sorted(BACKUP_ROOT.glob("genre_changes_*.json"))
                if not files:
                    return self._json(400, {"error": "no genre change to undo"})
                data = json.loads(files[-1].read_text())
                res = music_app.set_genres([(i, pid, new, old) for i, pid, old, new in data["changes"]])
                files[-1].rename(files[-1].with_suffix(".undone"))
                GENRE_ROWS.clear(); MUSIC_CACHE.pop("names", None)
                return self._json(200, {"restored": res["done"], "skipped": len(res["skipped"])})
            if rows is None:
                return self._json(400, {"error": "read the genres first"})
            mapping = json.loads(body or b"{}").get("map", {})
            changes = genre_clean.plan(rows, mapping)
            if action == "preview":
                return self._json(200, {"changed": len(changes), "examples": [
                    {"artist": a, "name": n, "old": o, "new": nw} for _, _, o, nw, n, a in changes[:60]]})
            if action == "apply":
                if not changes:
                    return self._json(400, {"error": "nothing to change"})
                BACKUP_ROOT.mkdir(exist_ok=True)
                bf = BACKUP_ROOT / f"genre_changes_{datetime.now():%Y%m%d_%H%M%S}.json"
                bf.write_text(json.dumps({"changes": [[i, pid, o, nw] for i, pid, o, nw, _, _ in changes]}))
                res = music_app.set_genres([(i, pid, o, nw) for i, pid, o, nw, _, _ in changes])
                GENRE_ROWS.clear(); MUSIC_CACHE.pop("names", None)  # the scan is outdated now
                return self._json(200, {"changed": res["done"], "skipped": len(res["skipped"]), "backup": str(bf)})
            return self._json(404, {"error": "unknown action"})
        except SystemExit as e:
            return self._json(500, {"error": str(e.code)})
        except (ValueError, AttributeError) as e:
            return self._json(400, {"error": f"bad request: {e}"})

    def do_POST(self):
        if not self._allowed(True):
            return self._json(403, {"error": "forbidden"})
        u = urlparse(self.path)
        q = parse_qs(u.query)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            return self._json(413, {"error": "file too large"})
        body = self.rfile.read(length)
        flag = lambda k: q.get(k, ["0"])[0] == "1"
        if setup_web.handle_post(self, u, q, body, on_saved=apply_settings):
            return
        if gigs_web.handle_post(self, u, q, body):
            return
        if queue_web.handle_post(self, u, q, body, convert_web.JOBS):
            return
        if convert_web.handle_post(self, u, q, body):
            return
        if u.path == "/api/music/suggest":  # {rows: [{pid, genres}]} -> {suggestions: {pid: [...]}}; needs the index from suggest-index
            st = MUSIC_CACHE.get("sugg")
            if not st or st["state"] != "ready" or "tree" not in MUSIC_CACHE:
                return self._json(409, {"error": "suggestions are not ready yet"})
            try:
                rows = json.loads(body or b"{}")["rows"]
                tree = MUSIC_CACHE["tree"]["playlists"]
                return self._json(200, {"suggestions": {r["pid"]: playlist_suggest.suggest(st["index"], tree, r.get("genres", "")) for r in rows}})
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"error": "bad request"})
        if u.path in ("/api/music/rating", "/api/music/addtoplaylist", "/api/music/removefromplaylist"):
            try:
                d = json.loads(body or b"{}")
                if u.path.endswith("rating"):
                    return self._json(200, {"rating": music_app.set_rating(str(d["track"]), d["stars"])})
                _member_set(str(d["track"]), None)   # the saved list is outdated now
                if u.path.endswith("removefromplaylist"):
                    return self._json(200, {"status": music_app.remove_from_playlist(str(d["track"]), str(d["playlist"]))})
                return self._json(200, {"status": music_app.add_to_playlist(str(d["track"]), str(d["playlist"]))})
            except (KeyError, ValueError, TypeError) as e:
                return self._json(400, {"error": f"bad request: {e}"})
            except SystemExit as e:
                return self._json(500, {"error": str(e.code)})
        if u.path.startswith("/api/genretool/"):
            return self._genretool(u.path.rsplit("/", 1)[1], body)
        if u.path == "/api/history/undo":
            if any(j.state == "applying" for j in list(JOBS.values())):
                return self._json(409, {"error": "a write is running; undo it when it has finished"})
            try:
                return self._json(200, history.undo(str(json.loads(body or b"{}")["id"])))
            except (ValueError, KeyError, TypeError) as e:
                return self._json(409, {"error": str(e)})
        if u.path == "/api/preview":
            opts = {k: flag(k) for k in ("bpm", "genre", "year", "cleanup", "overwrite", "quality")}
            if not (opts["bpm"] or opts["genre"] or opts["year"] or opts["cleanup"]):
                return self._json(400, {"error": "choose at least one thing to tag"})
            playlist_id = q.get("playlist", [""])[0] or None
            music = {"playlist": q.get("mplaylist", [""])[0] or None, "limit": PAGE_SIZE} if q.get("source") == ["music"] else None
            job = Job(q.get("name", ["playlist.txt"])[0], opts)
            with JOBS_LOCK:
                JOBS[job.id] = job
            threading.Thread(target=run_preview, args=(job, body, playlist_id, music), daemon=True).start()
            return self._json(200, {"id": job.id})
        if u.path == "/api/more":  # load the next page of the playlist into a finished preview
            job = JOBS.get(q.get("id", [""])[0])
            if not job or not job.from_music:
                return self._json(404, {"error": "unknown job"})
            with job.lock:
                if job.state != "ready" or job.more_running or job.src_loaded >= job.src_total:
                    return self._json(409, {"error": "nothing more to load right now"})
                job.more_running = True
            threading.Thread(target=run_more, args=(job,), daemon=True).start()
            return self._json(200, {"ok": True})
        if u.path == "/api/apply":
            job = JOBS.get(q.get("id", [""])[0])
            if not job:
                return self._json(404, {"error": "unknown job"})
            try:
                selection = parse_selection(job, json.loads(body or b"{}"))
            except (ValueError, json.JSONDecodeError) as e:
                return self._json(400, {"error": str(e)})
            with job.lock:
                if job.state != "ready":
                    return self._json(409, {"error": f"job is {job.state}; changes can be written once, after a preview"})
                job.state = "applying"
            threading.Thread(target=run_apply, args=(job, selection), daemon=True).start()
            return self._json(200, {"id": job.id})
        self._json(404, {"error": "not found"})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    apply_settings()
    gone = backup_cleanup.prune(BACKUP_ROOT)
    if gone:
        print(f"Deleted {len(gone)} backup folder(s) older than {backup_cleanup.MAX_AGE_DAYS} days: {', '.join(gone)}")
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    except OSError as e:
        sys.exit(f"Cannot start on port {a.port}: {e}. Try --port 8766.")
    url = f"http://127.0.0.1:{a.port}/"
    print(f"DJ Tag Tools running at {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
