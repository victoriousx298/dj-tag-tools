"""HTTP routes for the "Queue" tab (Spotify download queue) and the Import page's Spotify / Music steps.

Three Spotify playlists: "download" (to get), "problem" (needs a new download) and "downloaded" (done).
Problem tracks can be put back on the tool's own retry list (.spotify_retry.json): they show in the queue
but stay on the Problem playlist until a file for them is imported.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date
from pathlib import Path

import music_app
import playlist_tool
import settings
import spotify_client as sp
import track_match

ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "web" / "queue.html"
TOOLS_PAGE = ROOT / "web" / "tools.html"
RETRY_FILE = ROOT / ".spotify_retry.json"
_LOCK = threading.Lock()
_CACHE: dict = {"at": 0.0, "data": None}   # the playlists, read again after 60 s or after a move


def music_playlist_name(d: date | None = None) -> str:
    return (d or date.today()).strftime("%Y_%m_%d") + "_Import"


# ---------- retry list (problem tracks put back in the queue, not on a playlist) ----------

def retry_list() -> list[dict]:
    try:
        v = json.loads(RETRY_FILE.read_text())
        return v if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def _save_retry(items: list[dict]) -> None:
    tmp = RETRY_FILE.with_name(RETRY_FILE.name + ".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    tmp.replace(RETRY_FILE)


def retry_add(tracks: list[dict]) -> int:
    with _LOCK:
        items = retry_list()
        have = {t["uri"] for t in items}
        new = [{**t, "retry_since": date.today().isoformat()} for t in tracks if t.get("uri") and t["uri"] not in have]
        _save_retry(items + new)
    return len(new)


def retry_remove(uris) -> None:
    uris = set(uris)
    with _LOCK:
        _save_retry([t for t in retry_list() if t["uri"] not in uris])


# ---------- reading ----------

def queue(force: bool = False) -> dict:
    """{download: [...], problem: [...], retry: [...], queue: download + retry (each tagged with 'from')}"""
    if not force and _CACHE["data"] and time.time() - _CACHE["at"] < 60:
        return _CACHE["data"]
    pl = sp.playlists()
    dl, pr = sp.playlist_tracks(pl["download"]), sp.playlist_tracks(pl["problem"])
    on_problem = {t["uri"] for t in pr}
    retry = [t for t in retry_list() if t["uri"] in on_problem]   # gone from Problem (moved by hand): no longer a retry
    if len(retry) != len(retry_list()):
        retry_remove({t["uri"] for t in retry_list()} - {t["uri"] for t in retry})
    dl_uris = {t["uri"] for t in dl}
    q = [{**t, "from": "download"} for t in dl] + [{**t, "from": "retry"} for t in retry if t["uri"] not in dl_uris]
    q_uris = {t["uri"] for t in q}
    cands = q + [{**t, "from": "problem"} for t in pr if t["uri"] not in q_uris]   # an import may fix any Problem track
    data = {"download": dl, "problem": pr, "retry": retry, "queue": q, "candidates": cands}
    _CACHE.update(at=time.time(), data=data)
    return data


# ---------- moving ----------

def move(downloaded: list[dict], problem: list[dict]) -> dict:
    """Each item {uri, from: 'download'|'retry'}. Downloaded: off the queue (and off Problem) onto Downloaded.
    Problem: off Download onto Problem. Returns what undo() needs."""
    pl = sp.playlists()
    d_uris = [x["uri"] for x in downloaded]
    ON_PROBLEM = ("retry", "problem")
    p_uris = [x["uri"] for x in problem if x.get("from") not in ON_PROBLEM]   # already on Problem: nothing to do
    if d_uris:
        sp.move(d_uris, pl["downloaded"], [pl["download"], pl["problem"]])
        retry_remove(d_uris)
    if p_uris:
        sp.move(p_uris, pl["problem"], [pl["download"]])
    _CACHE["data"] = None
    return {"downloaded": downloaded, "problem": [x for x in problem if x.get("from") not in ON_PROBLEM]}


def undo(downloaded: list[dict], problem: list[dict]) -> None:
    pl = sp.playlists()
    back_dl = [x["uri"] for x in downloaded if x.get("from") not in ("retry", "problem")] + [x["uri"] for x in problem]
    back_pr = [x["uri"] for x in downloaded if x.get("from") in ("retry", "problem")]
    if downloaded:
        sp.remove(pl["downloaded"], [x["uri"] for x in downloaded])
    if problem:
        sp.remove(pl["problem"], [x["uri"] for x in problem])
    if back_dl:
        sp.add(pl["download"], back_dl)
    if back_pr:
        sp.add(pl["problem"], back_pr)
        retry_add([x for x in downloaded if x.get("from") == "retry"])
    _CACHE["data"] = None


# ---------- HTTP ----------

def _port(h) -> int:
    return h.server.server_address[1]


def status(h) -> dict:
    s = settings.load()
    return {"client_id": sp.client_id(), "logged_in": sp.logged_in(), "playlists": sp.playlists(),
            "redirect_uri": sp.redirect_uri(_port(h)), "folder": str(settings.music_folder()),
            "music_playlist": music_playlist_name(), "spotify_saved": bool(s.get("spotify_client_id"))}


def handle_get(h, u, q) -> bool:
    p = u.path
    try:
        if p == "/queue":
            h._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif p == "/tools":
            h._send(200, TOOLS_PAGE.read_bytes(), "text/html; charset=utf-8")
        elif p == "/spotify/login":
            h.send_response(302); h.send_header("Location", sp.login_url(_port(h))); h.send_header("Cache-Control", "no-store")
            h.send_header("Content-Length", "0"); h.end_headers()
        elif p == "/spotify/callback":
            if q.get("error"):
                raise sp.SpotifyError("Spotify login cancelled: " + q["error"][0])
            sp.finish_login(q.get("code", [""])[0], q.get("state", [""])[0], _port(h))
            _CACHE["data"] = None
            h.send_response(302); h.send_header("Location", "/queue?login=ok")
            h.send_header("Content-Length", "0"); h.end_headers()
        elif p == "/api/queue/status":
            h._json(200, status(h))
        elif p == "/api/queue/tracks":
            h._json(200, queue(force=q.get("fresh", ["0"])[0] == "1"))
        else:
            return False
    except (sp.SpotifyError, OSError, ValueError) as e:   # never drop the connection without an answer
        if p == "/spotify/callback":
            h._send(400, f"<p>{e}</p><p><a href='/queue'>Back to the Queue tab</a></p>".encode(), "text/html; charset=utf-8")
        else:
            h._json(409 if "Not logged in" in str(e) or "Client ID" in str(e) else 502, {"error": str(e)})
    return True


def handle_post(h, u, q, raw: bytes, convert_jobs: dict) -> bool:
    p = u.path
    if not (p.startswith("/api/queue/") or p.startswith("/api/tools/") or p == "/api/convert/music-import"):
        return False
    try:
        body = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        h._json(400, {"error": "bad json"}); return True
    try:
        if p == "/api/queue/settings":
            up = {}
            if "client_id" in body:
                up["spotify_client_id"] = str(body["client_id"]).strip()[:64]
            if isinstance(body.get("playlists"), dict):
                up["spotify_playlists"] = {k: sp.playlist_id(str(body["playlists"].get(k) or v))
                                           for k, v in sp.DEFAULT_PLAYLISTS.items()}
            settings.save(up); _CACHE["data"] = None
            h._json(200, status(h))
        elif p == "/api/tools/read":   # {text} or {url} -> {entries: [{artist, title}]}
            try:
                h._json(200, {"entries": playlist_tool.read(str(body.get("text") or ""), str(body.get("url") or ""))})
            except ValueError as e:
                h._json(400, {"error": str(e)})
        elif p == "/api/tools/search":   # {entries: [...]} (a few at a time) -> {results: [...]}
            h._json(200, {"results": [playlist_tool.search(e) for e in (body.get("entries") or [])[:20]
                                      if isinstance(e, dict) and e.get("title")]})
        elif p == "/api/tools/create":   # {name, uris, description} -> {url, ...}
            try:
                h._json(200, playlist_tool.create(str(body.get("name") or ""), list(body.get("uris") or []), str(body.get("description") or "")))
            except ValueError as e:
                h._json(400, {"error": str(e)})
        elif p == "/api/queue/logout":
            sp.logout(); h._json(200, status(h))
        elif p == "/api/queue/retry":   # {uris: [...]} or {all: true}: Problem tracks back into the queue (not the playlist)
            pr = queue()["problem"]
            pick = pr if body.get("all") else [t for t in pr if t["uri"] in set(body.get("uris") or [])]
            n = retry_add(pick); _CACHE["data"] = None
            h._json(200, {"added": n})
        elif p == "/api/queue/unretry":
            retry_remove(body.get("uris") or []); _CACHE["data"] = None
            h._json(200, {"ok": True})
        elif p == "/api/queue/match":   # {files: [{id, artist, title, seconds}]} -> matches against the queue
            qq = queue(force=True)["candidates"]
            h._json(200, {"queue": qq, "matches": track_match.match_all(body.get("files") or [], qq)})
        elif p == "/api/queue/move":   # {downloaded: [{uri, from}], problem: [{uri, from}]}
            moved = move(body.get("downloaded") or [], body.get("problem") or [])
            h._json(200, {"moved": moved})
        elif p == "/api/queue/undo":
            undo(body.get("downloaded") or [], body.get("problem") or [])
            h._json(200, {"ok": True})
        elif p == "/api/convert/music-import":   # ?id=<import job> {rows: [row ids]} -> add those files to Music
            job = convert_jobs.get(q.get("id", [""])[0])
            if not job:
                h._json(404, {"error": "unknown job"}); return True
            res = {r["id"]: r for r in job.results}
            paths = []
            for i in body.get("rows") or []:
                r = job.rows[int(i)]
                x = res.get(r["id"])
                path = x["new_path"] if x and x.get("result") == "ok" else r["path"]
                if not r.get("deleted") and path.lower().endswith(".mp3") and Path(path).is_file():
                    paths.append(path)
            if not paths:
                h._json(400, {"error": "no MP3 files to add"}); return True
            name = music_playlist_name()
            h._json(200, {"playlist": name, **music_app.import_files(paths, name)})
        else:
            h._json(404, {"error": "not found"})
    except sp.SpotifyError as e:
        h._json(502, {"error": str(e)})
    except SystemExit as e:   # music_app reports Music errors this way
        h._json(502, {"error": str(e)})
    return True
