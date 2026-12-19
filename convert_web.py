"""HTTP routes for the "Import" tab. Hooked into webui.Handler."""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import threading
from pathlib import Path
from urllib.parse import parse_qs

import convert_tool as ct
import quality_tool

PAGE = Path(__file__).resolve().parent / "web" / "convert.html"
BACKUP_ROOT = Path(__file__).resolve().parent / "backups"
import settings
DEFAULT_FOLDER = settings.music_folder()
JOBS: dict[str, "CJob"] = {}
_LIB: dict = {"at": 0.0, "index": None}   # Music library titles for the duplicate check, read again after 10 min
_LIB_LOCK = threading.Lock()


def library_index():
    import time
    import music_app
    import track_match
    with _LIB_LOCK:
        if not _LIB["index"] or time.time() - _LIB["at"] > 600:
            _LIB.update(index=track_match.LibraryIndex(music_app.library_signatures()), at=time.time())
        return _LIB["index"]


def dupes(job: "CJob") -> dict:
    """{library: {row id: [library tracks]}, folder: {row id: [row ids]}, error}"""
    import track_match
    files = [{"id": r["id"], "artist": r.get("artist") or "", "title": r.get("title") or "", "seconds": r.get("seconds") or 0}
             for r in job.rows if not r.get("deleted") and r.get("title")]
    out = {"library": {}, "folder": track_match.folder_dupes(files), "error": ""}
    try:
        ix = library_index()
        for f in files:
            hit = ix.find(f)
            if hit:
                out["library"][f["id"]] = hit
    except (SystemExit, Exception) as e:   # Music not reachable: the folder check still works
        out["error"] = str(e)
    return out


class CJob:
    def __init__(self, folder: Path, recursive: bool, quality: bool = True):
        self.want_quality, self.quality, self.q_done, self.q_total, self.q_running = quality, {}, 0, 0, False
        self.id = secrets.token_urlsafe(8)
        self.folder, self.recursive = folder, recursive
        self.state, self.message, self.error = "scanning", "Starting…", ""   # scanning | ready | applying | done | error
        self.done = self.total = 0
        self.rows: list[dict] = []
        self.results: list[dict] = []
        self.backup_dir = ""
        self.lock = threading.Lock()

    def progress(self, d: int, t: int, m: str) -> None:
        self.done, self.total, self.message = d, t, m

    def to_json(self) -> dict:
        d = {"id": self.id, "state": self.state, "message": self.message, "done": self.done, "total": self.total,
             "error": self.error, "folder": str(self.folder), "backup_dir": self.backup_dir, "results": self.results}
        if self.state in ("ready", "applying", "done"):
            d["rows"] = [{k: r[k] for k in ("id", "kind", "name", "rel", "path", "artist", "title", "bitrate", "bitrate_text",
                                            "error", *ct.EXTRA_KEYS)} | {"deleted": bool(r.get("deleted"))} for r in self.rows]
            d["plan"] = ct.plan(self.rows, {})
        return d


def _scan(job: CJob) -> None:
    try:
        job.rows = ct.scan_folder(job.folder, job.recursive, job.progress)
        job.state = "ready"
    except Exception as e:
        job.state, job.error = "error", str(e)
        return
    if job.want_quality:
        job.q_total, job.q_done, job.q_running = len(job.rows), 0, True
        try:
            for r in job.rows:
                try:
                    job.quality[r["id"]] = quality_tool.cached_analyse(r["path"])
                except Exception as e:  # file moved/renamed meanwhile
                    job.quality[r["id"]] = {"error": str(e)[:100]}
                job.q_done += 1
        finally:
            job.q_running = False


def _apply(job: CJob, edits: dict, selected: set[int]) -> None:
    try:
        job.results, job.backup_dir = ct.apply(job.rows, edits, selected, BACKUP_ROOT, job.progress)
        job.state = "done"
    except Exception as e:
        job.state, job.error = "error", str(e)


def pick_folder(start: str) -> str:
    """Native macOS folder dialog (the server runs on the user's own Mac). '' if cancelled."""
    s = Path(start).expanduser()
    s = s if s.is_dir() else DEFAULT_FOLDER
    script = ('on run argv\nPOSIX path of (choose folder with prompt "Choose a folder with WAV / MP3 files" '
              'default location POSIX file (item 1 of argv))\nend run')
    r = subprocess.run(["osascript", "-e", script, str(s)], capture_output=True, text=True, timeout=600)
    return r.stdout.strip() if r.returncode == 0 else ""


def _edits(body: dict) -> tuple[dict[int, dict], set[int]]:
    edits: dict[int, dict] = {}
    sel: set[int] = set()
    for r in body.get("rows", []):
        i = int(r["id"])
        e = {}
        for k in ("artist", "title", "year", "filename"):
            if isinstance(r.get(k), str):
                e[k] = r[k]
        edits[i] = e
        if r.get("selected"):
            sel.add(i)
    return edits, sel


AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav"}


def send_audio(h, path: str) -> None:
    """Stream an MP3/WAV with HTTP Range support (so the browser can seek). 404 if missing or another type."""
    ctype = AUDIO_TYPES.get(os.path.splitext(path)[1].lower())
    if not ctype or not os.path.isfile(path):
        return h._json(404, {"error": "no audio"})
    size, start, end, code = os.path.getsize(path), 0, None, 200
    m = re.match(r"bytes=(\d*)-(\d*)$", h.headers.get("Range", ""))
    if m and size:
        if m.group(1):
            start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
        elif m.group(2):
            start = max(size - int(m.group(2)), 0); end = size - 1
        end = min(end if end is not None else size - 1, size - 1)
        if start > end:
            h.send_response(416); h.send_header("Content-Range", f"bytes */{size}"); h.end_headers(); return
        code = 206
    else:
        end = size - 1
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Accept-Ranges", "bytes")
    h.send_header("Content-Length", str(max(end - start + 1, 0)))
    if code == 206:
        h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    h.end_headers()
    try:
        with open(path, "rb") as f:
            f.seek(start); left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                h.wfile.write(chunk); left -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        pass


def handle_get(h, u, q) -> bool:
    p = u.path
    if p in ("/", "/convert", "/convert.html"):
        h._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
    elif p == "/columns.js":
        h._send(200, (PAGE.parent / "columns.js").read_bytes(), "text/javascript; charset=utf-8")
    elif p == "/api/convert/config":
        h._json(200, {"default_folder": str(DEFAULT_FOLDER), "ffmpeg": bool(ct.FFMPEG), "backup_root": str(BACKUP_ROOT)})
    elif p == "/api/convert/quality":
        job = JOBS.get(q.get("id", [""])[0])
        h._json(200, {"running": job.q_running, "done": job.q_done, "total": job.q_total, "results": job.quality}) if job \
            else h._json(404, {"error": "unknown job"})
    elif p == "/api/convert/dupes":   # already in the Music library, or twice in this folder
        job = JOBS.get(q.get("id", [""])[0])
        h._json(200, dupes(job)) if job else h._json(404, {"error": "unknown job"})
    elif p == "/api/convert/job":
        job = JOBS.get(q.get("id", [""])[0])
        h._json(200, job.to_json()) if job else h._json(404, {"error": "unknown job"})
    elif p in ("/api/convert/details", "/api/convert/cover", "/api/convert/audio", "/api/convert/waveform"):
        job = JOBS.get(q.get("id", [""])[0])
        try:
            i = int(q.get("row", ["-1"])[0])
            row = job.rows[i] if job and i >= 0 else None
        except (ValueError, IndexError):
            row = None
        if row is None:
            return h._json(404, {"error": "unknown track"}) or True
        path = Path(row["path"])
        try:
            if p.endswith("audio"):
                send_audio(h, str(path))
            elif p.endswith("waveform"):
                import waveform
                h._json(200, {"peaks": waveform.get(path)}) if path.is_file() else h._json(404, {"error": "no audio"})
            elif p.endswith("details"):
                h._json(200, ct.read_details(path))
            else:
                c = ct.read_cover(path)
                h._send(200, c[0], c[1]) if c else h._json(404, {"error": "no cover"})
        except Exception as e:
            h._json(500, {"error": str(e)})
    else:
        return False
    return True


def handle_post(h, u, q, raw: bytes) -> bool:
    p = u.path
    if not p.startswith("/api/convert/"):
        return False
    try:
        body = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        h._json(400, {"error": "bad json"})
        return True
    if p == "/api/convert/pick":
        h._json(200, {"path": pick_folder(str(body.get("start") or DEFAULT_FOLDER))})
    elif p == "/api/convert/scan":
        folder = Path(str(body.get("path") or "")).expanduser()
        if not folder.is_dir():
            return h._json(400, {"error": f"not a folder: {folder}"}) or True
        job = CJob(folder.resolve(), bool(body.get("recursive", True)), bool(body.get("quality", True)))
        JOBS[job.id] = job
        threading.Thread(target=_scan, args=(job,), daemon=True).start()
        h._json(200, {"id": job.id})
    elif p == "/api/convert/delete":   # move files to the Trash (recoverable), only while the preview is open
        job = JOBS.get(q.get("id", [""])[0])
        if not job:
            return h._json(404, {"error": "unknown job"}) or True
        if job.state != "ready":
            return h._json(409, {"error": f"job is {job.state}; scan the folder again"}) or True
        deleted, failed = [], []
        for i in body.get("rows", []):
            try:
                r = job.rows[int(i)]
                if r.get("deleted"):
                    continue
                if Path(r["path"]).exists():
                    r["trashed"] = ct.trash(Path(r["path"]))
                r["deleted"] = True
                deleted.append(r["id"])
            except (ValueError, IndexError, TypeError):
                failed.append({"id": i, "error": "unknown track"})
            except Exception as e:
                failed.append({"id": i, "error": str(e)})
        h._json(200, {"deleted": deleted, "failed": failed})
    elif p == "/api/convert/undelete":   # put files deleted in this preview back from the Trash
        job = JOBS.get(q.get("id", [""])[0])
        if not job:
            return h._json(404, {"error": "unknown job"}) or True
        if job.state != "ready":
            return h._json(409, {"error": f"job is {job.state}"}) or True
        restored, failed = [], []
        for i in body.get("rows", []):
            try:
                r = job.rows[int(i)]
                if r.get("deleted"):
                    ct.restore(r.get("trashed", ""), Path(r["path"]))
                    r["deleted"] = False; r.pop("trashed", None)
                restored.append(r["id"])
            except (ValueError, IndexError, TypeError):
                failed.append({"id": i, "error": "unknown track"})
            except Exception as e:
                failed.append({"id": i, "error": str(e)})
        h._json(200, {"restored": restored, "failed": failed})
    elif p in ("/api/convert/plan", "/api/convert/apply"):
        job = JOBS.get(q.get("id", [""])[0])
        if not job:
            return h._json(404, {"error": "unknown job"}) or True
        edits, sel = _edits(body)
        if p.endswith("plan"):
            h._json(200, {"plan": ct.plan(job.rows, edits)})
        else:
            with job.lock:
                if job.state != "ready":
                    return h._json(409, {"error": f"job is {job.state}; scan the folder again for another run"}) or True
                job.state = "applying"
            threading.Thread(target=_apply, args=(job, edits, sel), daemon=True).start()
            h._json(200, {"id": job.id})
    else:
        h._json(404, {"error": "not found"})
    return True
