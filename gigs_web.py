"""The Gigs tab: routes for the gig database (gigs.py)."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import gig_sources
import gigs
import music_app
import settings

PAGE = Path(__file__).resolve().parent / "web" / "gigs.html"
LOCK = threading.Lock()                 # one change to the database at a time
SYNC = {"running": False, "step": "", "problems": [], "new": 0}


def chosen_calendars() -> list[str]:
    c = settings.load().get("gig_calendars")
    return c if isinstance(c, list) else ["DJ"]


def run_sync() -> None:
    """Read all sources (slow parts without the lock), then store and match. A failing source is reported
    and the others are still taken."""
    problems, data = [], {}
    names = chosen_calendars()
    steps = (("histories", "Reading Rekordbox histories…", lambda: gig_sources.rekordbox_histories(settings.rekordbox_db())),
             ("traktor", "Reading Traktor histories…", lambda: gig_sources.traktor_histories(gig_sources.traktor_folders())),
             ("events", "Reading your calendar…", lambda: gig_sources.calendar_events(names)),
             ("library", "Reading your Music library…", music_app.library_signatures))
    try:
        for key, label, read in steps:
            SYNC["step"] = label
            try:
                data[key] = read()
            except SystemExit as e:   # the readers were written for the command line
                problems.append(f"{label[:-1]} failed: {e.code}")
            except Exception as e:
                problems.append(f"{label[:-1]} failed: {e}")
        with LOCK:
            con = gigs.connect()
            try:
                known = {r["path"] for r in con.execute("SELECT path FROM streamnames")}
                SYNC["step"] = "Looking up streaming tracks…"
                for path, (artist, title) in gig_sources.resolve_streaming(data.get("histories", []), known).items():
                    con.execute("INSERT OR REPLACE INTO streamnames VALUES (?,?,?)", (path, artist, title))
                SYNC["step"] = "Matching tracks…"
                gigs.backup(con)
                with con:
                    if "events" in data:
                        gigs.store_events(con, data["events"], names)
                    if "library" in data:
                        gigs.store_library(con, data["library"])
                    SYNC["new"] = gigs.store_histories(con, data.get("histories", []) + data.get("traktor", []))
                    gigs.autolink(con)
                    gigs.match_tracks(con)
                    gigs.set_meta(con, "synced", datetime.now().replace(microsecond=0).isoformat())
            finally:
                con.close()
    except Exception as e:
        problems.append(f"Update failed: {e}")
    finally:
        SYNC.update(running=False, step="", problems=problems)


def _with_db(fn, write: bool = False):
    with LOCK:
        con = gigs.connect()
        try:
            if write:
                gigs.backup(con, min_age=3600)
            with con:
                return fn(con)
        finally:
            con.close()


def handle_get(h, u, q) -> bool:
    if u.path == "/gigs":
        h._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        return True
    if not u.path.startswith("/api/gigs/"):
        return False
    one = lambda k: q.get(k, [""])[0]
    if u.path == "/api/gigs/sync":
        h._json(200, SYNC)
    elif u.path == "/api/gigs/state":
        h._json(200, {**_with_db(gigs.overview), "sync": SYNC})
    elif u.path == "/api/gigs/tracks":
        h._json(200, {"parts": _with_db(lambda c: gigs.tracklist(c, one("segs").split(",")))})
    elif u.path == "/api/gigs/played":
        h._json(200, _with_db(lambda c: gigs.played(c, one("q"), one("gig"))))
    elif u.path == "/api/gigs/library":
        h._json(200, {"tracks": _with_db(lambda c: gigs.search_library(c, one("q")))})
    elif u.path == "/api/gigs/calendars":
        try:
            h._json(200, {"all": gig_sources.calendar_names(), "chosen": chosen_calendars()})
        except Exception as e:
            h._json(500, {"error": str(e)})
    else:
        h._json(404, {"error": "not found"})
    return True


def _action(con, what: str, d: dict):
    segs = [str(s) for s in d.get("segs") or []]
    if what == "assign":
        gigs.assign(con, segs, str(d.get("event") or ""), str(d.get("title") or ""), str(d.get("date") or ""))
    elif what == "assign-many":
        for item in d["items"]:
            gigs.assign(con, [str(s) for s in item["segs"]], str(item["event"]))
    elif what == "state":
        gigs.set_state(con, segs, str(d["state"]))
    elif what == "split":
        gigs.split(con, str(d["history"]), int(d["pos"]), bool(d.get("on", True)))
    elif what == "match":
        gigs.set_match(con, str(d["key"]), str(d.get("music_id") or ""), str(d.get("how") or ""))
    elif what == "tracklist":
        return gigs.add_tracklist(con, str(d.get("text") or ""), str(d.get("event") or ""),
                                  str(d.get("title") or ""), str(d.get("date") or ""))
    elif what == "delete-tracklist":
        gigs.delete_tracklist(con, str(d["history"]))
    else:
        raise KeyError(what)
    return {"ok": True}


def _made() -> list[str]:
    """Music playlists this tool made (only those can be undone)."""
    return _with_db(lambda c: [i for i in gigs._meta(c, "playlists").split(",") if i])


def _make_playlist(name: str, ids: list[str]) -> tuple[int, dict]:
    if not name or not ids:
        return 400, {"error": "Give the playlist a name; it needs at least one track from your library."}
    try:
        r = music_app.create_playlist(name, ids)
    except SystemExit as e:
        return 500, {"error": str(e.code)}
    if r["status"] == "exists":
        return 409, {"error": f"Music already has a playlist called “{name}”. Choose another name."}
    keep = ",".join((_made() + [r["id"]])[-50:])
    _with_db(lambda c: gigs.set_meta(c, "playlists", keep))
    return 200, {"id": r["id"], "added": r["added"]}


def _delete_playlist(pid: str) -> tuple[int, dict]:
    if pid not in _made():
        return 400, {"error": "Only a playlist made here can be removed."}
    try:
        music_app.delete_playlist(pid)
    except SystemExit as e:
        return 500, {"error": str(e.code)}
    return 200, {"ok": True}


def handle_post(h, u, q, body: bytes) -> bool:
    if not u.path.startswith("/api/gigs/"):
        return False
    what = u.path.rsplit("/", 1)[1]
    if what == "sync":
        with LOCK:
            start = not SYNC["running"]
            if start:
                SYNC.update(running=True, step="Starting…", problems=[], new=0)
        if start:
            threading.Thread(target=run_sync, daemon=True).start()
        h._json(200, SYNC)
        return True
    try:
        d = json.loads(body or b"{}")
        if what == "playlist":
            ids = [int(i) for i in d["gigs"]]
            plan = _with_db(lambda c: gigs.playlist_plan(c, ids, int(d.get("min") or 1)))
            if d.get("preview"):
                h._json(200, plan)
            else:
                h._json(*_make_playlist(str(d.get("name") or "").strip()[:100], [t["id"] for t in plan["tracks"]]))
        elif what == "delete-playlist":
            h._json(*_delete_playlist(str(d["id"])))
        elif what == "calendars":
            settings.save({"gig_calendars": [str(n) for n in d["names"]]})
            h._json(200, {"ok": True})
        elif what == "read-tracklist":   # look before adding: what would be taken from the text
            lines = [l for l in str(d.get("text") or "").splitlines() if l.strip()]
            h._json(200, {"tracks": gigs.parse_tracklist("\n".join(lines)), "lines": len(lines)})
        else:
            h._json(200, _with_db(lambda c: _action(c, what, d), write=True))
    except KeyError:
        h._json(400, {"error": "bad request"})
    except (ValueError, TypeError) as e:
        h._json(400, {"error": str(e)})
    return True
