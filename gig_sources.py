"""Read the gig database's sources: Rekordbox play histories (from a temporary copy of master.db) and the
macOS Calendar app. Both are read-only."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import rekordbox_bpm_sync as bpm_tool
import spotify_client as sp


def _iso(d) -> str:
    """Rekordbox times are already local."""
    return d.replace(tzinfo=None, microsecond=0).isoformat() if d else ""


def rekordbox_histories(db_path: Path) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="rbcopy_") as tmp:
        db = bpm_tool._open_db_copy(db_path, tmp)
        try:
            out = []
            for h in db.get_history().all():
                if h.Attribute != 0:   # a year or month folder
                    continue
                plays = []
                for song in sorted(h.Songs, key=lambda s: s.TrackNo or 0):
                    c = song.Content
                    if c is None:
                        continue
                    plays.append({"pos": len(plays) + 1, "at": _iso(song.created_at), "artist": c.ArtistName or "",
                                  "title": c.Title or "", "seconds": c.Length or 0, "path": c.FolderPath or "",
                                  "added": _iso(c.created_at)})
                out.append({"id": str(h.UUID or h.ID), "source": "rekordbox", "name": h.Name or "",
                            "created": _iso(h.created_at), "plays": plays})
            return out
        finally:
            try:
                db.close()
            except Exception:
                pass


def traktor_folders() -> list[Path]:
    return sorted((Path.home() / "Documents" / "Native Instruments").glob("Traktor*/History"))


def traktor_histories(folders: list[Path]) -> list[dict]:
    """Traktor's history_*.nml files. Only tracks Traktor marks as played to the audience are taken."""
    out: dict[str, dict] = {}
    for f in (f for folder in folders for f in sorted(folder.glob("history_*.nml"))):
        try:
            root = ET.parse(f).getroot()
        except (ET.ParseError, OSError):
            continue
        tracks = {}
        for e in root.findall("./COLLECTION/ENTRY"):
            loc, info = e.find("LOCATION"), e.find("INFO")
            if loc is None:
                continue
            key = loc.get("VOLUME", "") + loc.get("DIR", "") + loc.get("FILE", "")
            path = (loc.get("DIR", "") + loc.get("FILE", "")).replace("/:", "/")
            tracks[key] = {"artist": e.get("ARTIST") or "", "title": e.get("TITLE") or Path(loc.get("FILE", "")).stem,
                           "seconds": int(float(info.get("PLAYTIME") or 0)) if info is not None else 0, "path": path,
                           "added": (info.get("IMPORT_DATE") or "").replace("/", "-") if info is not None else ""}
        plays = []
        for e in root.findall("./PLAYLISTS//PLAYLIST/ENTRY"):
            key, x = e.find("PRIMARYKEY"), e.find("EXTENDEDDATA")
            if key is None or x is None or x.get("PLAYEDPUBLIC") != "1" or key.get("KEY") not in tracks:
                continue
            d, secs = int(x.get("STARTDATE") or 0), int(x.get("STARTTIME") or 0)
            try:
                at = datetime(d >> 16, (d >> 8) & 255, d & 255) + timedelta(seconds=secs)
            except ValueError:
                continue
            t = tracks[key.get("KEY")]
            added = "-".join(p.zfill(2) for p in t["added"].split("-")) if t["added"] else ""
            plays.append({**t, "added": added, "pos": len(plays) + 1, "at": at.isoformat()})
        if plays:   # the same file may sit in several Traktor folders
            out["traktor-" + f.stem] = {"id": "traktor-" + f.stem, "source": "traktor",
                                        "name": f"TRAKTOR {plays[0]['at'][:10]}", "created": plays[0]["at"], "plays": plays}
    return list(out.values())


def resolve_streaming(histories: list[dict], known: set[str]) -> dict[str, tuple[str, str]]:
    """Rekordbox encrypts the names of Spotify tracks; ask Spotify for them if you are logged in (Queue tab).
    Returns {path: (artist, title)} for the ones found; problems are ignored (they stay 'streaming')."""
    paths = {p["path"] for h in histories for p in h["plays"]
             if p["title"].startswith("$A7:") and p["path"].startswith("spotify:track:")} - known
    out: dict[str, tuple[str, str]] = {}
    if not paths or not sp.logged_in():
        return out
    for path in sorted(paths):
        try:
            t = sp.track_info(sp._call("GET", f"/tracks/{path.rsplit(':', 1)[1]}"))
        except Exception:   # not connected, offline, rate limit: try again next time
            break
        if t["name"]:
            out[path] = (", ".join(t["artists"]), t["name"])
    return out


_JXA = r"""
function run(argv) {
  const app = Application("Calendar");
  if (argv[0] === "names") return JSON.stringify(app.calendars.name());
  const out = [];
  for (const name of JSON.parse(argv[1])) {
    for (const cal of app.calendars.whose({name: name})()) {
      const e = cal.events;   // bulk reads: one request per property
      const uid = e.uid(), s = e.startDate(), end = e.endDate(), n = e.summary(), lo = e.location(), al = e.alldayEvent();
      for (let i = 0; i < uid.length; i++)
        if (s[i]) out.push({uid: uid[i], calendar: name, title: n[i] || "", start: s[i].getTime(),
                            end: (end[i] || s[i]).getTime(), location: lo[i] || "", allday: !!al[i]});
    }
  }
  return JSON.stringify(out);
}
"""


def _calendar(*args: str):
    if sys.platform != "darwin":
        raise RuntimeError("The Calendar app can only be read on a Mac.")
    try:
        p = subprocess.run(["osascript", "-l", "JavaScript", "-e", _JXA, *args], capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Calendar did not answer. If macOS is asking for permission, allow it and try again.") from None
    if p.returncode:
        if "-1743" in p.stderr or "not allowed" in p.stderr.lower():
            raise RuntimeError("macOS did not allow reading Calendar. Turn it on under System Settings > "
                               "Privacy & Security > Automation, for the Terminal app > Calendar.")
        raise RuntimeError("Calendar: " + p.stderr.strip()[-300:])
    return json.loads(p.stdout)


def calendar_names() -> list[str]:
    return list(dict.fromkeys(_calendar("names")))


def _local(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000).replace(microsecond=0).isoformat()


def calendar_events(names: list[str]) -> list[dict]:
    """Events of these calendars. A repeating event counts once, on its first date."""
    return [{**e, "start": _local(e["start"]), "end": _local(e["end"])} for e in _calendar("events", json.dumps(names))]
