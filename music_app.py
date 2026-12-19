"""Read playlists and tracks straight from the macOS Music app (formerly iTunes).

Music keeps its library in a private binary file, so we ask the app itself (JavaScript for
Automation via `osascript`). This is read-only. The first call makes macOS ask once whether
the tool may control "Music"; the Music app is started if it is not running.

Entries come back shaped like the rows of an iTunes TXT export (Name / Artist / Location), plus
"Date Added", so the rest of the tool treats them like an uploaded playlist.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

LIBRARY_ID = ""  # "playlist id" meaning the whole library

_JXA = r"""
function run(argv) {
  const m = Application("Music");
  const mode = argv[0];
  if (mode === "playlists") {  // names only: no track counts, no folder walk (both are slow)
    const up = m.userPlaylists, ids = up.persistentID(), names = up.name(), smart = up.smart(), kind = up.specialKind();
    const out = [];
    for (let i = 0; i < ids.length; i++)   // "add": a normal playlist a track can be added to (not smart, not the library itself)
      out.push({id: ids[i], name: names[i], add: !smart[i] && kind[i] === "none"});
    return JSON.stringify({playlists: out});
  }
  if (mode === "counts") {  // argv[1] = JSON list of playlist ids ("" = whole library) -> {id: track count}
    const want = JSON.parse(argv[1]), up = m.userPlaylists, uid = up.persistentID(), pos = {}, out = {};
    for (let i = 0; i < uid.length; i++) pos[uid[i]] = i;
    for (const id of want) {
      try { out[id] = id === "" ? m.libraryPlaylists[0].tracks.length : (pos[id] !== undefined ? up[pos[id]].tracks.length : 0); } catch (e) { out[id] = null; }
    }
    return JSON.stringify(out);
  }
  if (mode === "page") {  // argv[1] = playlist id or "" (library), argv[2] = offset, argv[3] = limit: newest-added tracks first
    let tr;
    if (argv[1]) {
      const hit = m.playlists.whose({persistentID: argv[1]});
      if (!hit.length) throw new Error("playlist not found in Music");
      tr = hit[0].tracks;
    } else tr = m.libraryPlaylists[0].tracks;
    // every property except the file location is read for the whole playlist in one go (fast); the location is slow, so only for the page
    const da = tr.dateAdded(), n = da.length, idx = [];
    for (let i = 0; i < n; i++) idx.push(i);
    const ts = d => d ? d.getTime() : 0;
    idx.sort((a, b) => ts(da[b]) - ts(da[a]) || a - b);
    const off = parseInt(argv[2] || "0", 10), lim = parseInt(argv[3] || "100", 10);
    const nm = tr.name(), ar = tr.artist(), pid = tr.persistentID(), rt = tr.rating(), gn = tr.genre(), bp = tr.bpm(), items = [];
    for (const i of idx.slice(off, off + lim)) {
      const lo = tr[i].location();
      items.push({Name: nm[i] || "", Artist: ar[i] || "", Location: lo ? String(lo) : "", Added: da[i] ? da[i].toISOString() : "",
                  PersistentID: pid[i], Rating: rt[i] || 0, Genre: gn[i] || "", Bpm: bp[i] || 0});
    }
    return JSON.stringify({total: n, items: items});
  }
  if (mode === "tree") {  // every playlist and folder with its parent folder (about 10 ms per item, so ~20 s once)
    const pl = m.playlists, cls = pl.class().map(String), ids = pl.persistentID(), names = pl.name();
    const up = m.userPlaylists, uid = up.persistentID(), usm = up.smart(), ukd = up.specialKind(), info = {};   // folders have no "smart"/"specialKind"
    for (let i = 0; i < uid.length; i++) info[uid[i]] = [usm[i], ukd[i]];
    const out = [];
    for (let i = 0; i < ids.length; i++) {
      const inf = info[ids[i]];
      if (cls[i] === "libraryPlaylist" || (inf && inf[1] !== "none")) continue;
      let parent = ""; try { parent = pl[i].parent.persistentID(); } catch (e) {}
      const folder = cls[i] === "folderPlaylist";
      out.push({id: ids[i], name: names[i], parent: parent, folder: folder, add: !folder && !!inf && !inf[0]});
    }
    return JSON.stringify({playlists: out});
  }
  if (mode === "plgenres") {  // argv[1] = JSON list of playlist ids -> how many tracks of each genre field they hold, plus the library total
    const want = JSON.parse(argv[1]), up = m.userPlaylists, uid = up.persistentID(), pos = {};
    for (let i = 0; i < uid.length; i++) pos[uid[i]] = i;
    const tally = g => { const c = {}; for (const x of g) c[x || ""] = (c[x || ""] || 0) + 1; return c; };
    const pl = {};
    for (const id of want) if (pos[id] !== undefined) pl[id] = tally(up[pos[id]].tracks.genre());
    return JSON.stringify({lib: tally(m.libraryPlaylists[0].tracks.genre()), pl: pl});
  }
  if (mode === "member") {  // argv[1] = track persistentID -> ids of every playlist holding it
    const hit = m.libraryPlaylists[0].tracks.whose({persistentID: argv[1]});
    if (!hit.length) throw new Error("track not found in Music");
    return JSON.stringify({ids: hit[0].playlists.persistentID()});
  }
  if (mode === "rate") {  // argv[1] = track persistentID, argv[2] = rating 0..100 (20 per star)
    const hit = m.libraryPlaylists[0].tracks.whose({persistentID: argv[1]});
    if (!hit.length) throw new Error("track not found in Music");
    hit[0].rating = parseInt(argv[2], 10);
    return JSON.stringify({rating: hit[0].rating()});
  }
  if (mode === "addto") {  // argv[1] = track persistentID, argv[2] = playlist persistentID
    const hit = m.libraryPlaylists[0].tracks.whose({persistentID: argv[1]});
    if (!hit.length) throw new Error("track not found in Music");
    const pl = m.userPlaylists.whose({persistentID: argv[2]});
    if (!pl.length) throw new Error("playlist not found in Music");
    if (pl[0].tracks.whose({persistentID: argv[1]}).length) return JSON.stringify({status: "exists"});
    m.duplicate(hit[0], {to: pl[0]});
    return JSON.stringify({status: "added"});
  }
  if (mode === "libsig") {  // every library track: name, artist, length, id (bulk reads only, fast)
    const tr = m.libraryPlaylists[0].tracks;
    return JSON.stringify({name: tr.name(), artist: tr.artist(), duration: tr.duration(), id: tr.persistentID()});
  }
  if (mode === "import") {  // argv[1] = JSON list of file paths, argv[2] = playlist name (made if missing)
    const paths = JSON.parse(argv[1]), name = argv[2];
    let pl = null;
    const up = m.userPlaylists, nm = up.name(), sm = up.smart(), sk = up.specialKind();
    for (let i = 0; i < nm.length; i++) if (nm[i] === name && !sm[i] && sk[i] === "none") { pl = up[i]; break; }
    const made = !pl;
    if (!pl) pl = m.make({new: "playlist", withProperties: {name: name}});
    const out = [];
    for (const f of paths) {   // Music copies the file into its media folder when "Copy files to Music Media folder" is on
      try { const t = m.add(Path(f), {to: pl}); out.push({path: f, id: t ? t.persistentID() : ""}); }
      catch (e) { out.push({path: f, error: String(e)}); }
    }
    return JSON.stringify({playlist_id: pl.persistentID(), made: made, results: out});
  }
  if (mode === "unplay") {  // argv[1] = track persistentID, argv[2] = playlist persistentID: remove from that playlist only
    const pl = m.userPlaylists.whose({persistentID: argv[2]});
    if (!pl.length) throw new Error("playlist not found in Music");
    const hit = pl[0].tracks.whose({persistentID: argv[1]});
    if (!hit.length) return JSON.stringify({status: "absent"});
    m.delete(hit[0]);
    return JSON.stringify({status: "removed"});
  }
  if (mode === "genres") {  // one bulk read of every track's genre, only when asked for
    const tr = m.libraryPlaylists[0].tracks;
    const ids = tr.persistentID(), g = tr.genre(), nm = tr.name(), ar = tr.artist();
    const out = [];
    for (let i = 0; i < ids.length; i++) out.push([i, ids[i], g[i] || "", nm[i] || "", ar[i] || ""]);
    return JSON.stringify(out);
  }
  if (mode === "setgenres") {  // argv[1] = [[index, persistentID, expectedOld, new], ...]
    const tr = m.libraryPlaylists[0].tracks;
    let done = 0; const skipped = [];
    for (const [i, id, old, nw] of JSON.parse(argv[1])) {
      let t = tr[i];
      try { if (t.persistentID() !== id) throw 0; } catch (e) {
        const hit = tr.whose({persistentID: id}); if (!hit.length) { skipped.push(id); continue; } t = hit[0];
      }
      if ((t.genre() || "") !== old) { skipped.push(id); continue; }  // changed meanwhile: leave it alone
      t.genre = nw; done++;
    }
    return JSON.stringify({done: done, skipped: skipped});
  }
  if (mode === "newpl") {  // argv[1] = name, argv[2] = JSON list of persistentIDs: a new playlist, never an existing one
    const name = argv[1], ids = JSON.parse(argv[2]);
    if (m.userPlaylists.name().indexOf(name) >= 0) return JSON.stringify({status: "exists"});
    const tr = m.libraryPlaylists[0].tracks, all = tr.persistentID(), pos = {};
    for (let i = 0; i < all.length; i++) pos[all[i]] = i;
    const pl = m.make({new: "playlist", withProperties: {name: name}});
    let added = 0;
    for (const id of ids) {
      if (pos[id] === undefined) continue;
      try { m.duplicate(tr[pos[id]], {to: pl}); added++; } catch (e) {}
    }
    return JSON.stringify({status: "made", id: pl.persistentID(), added: added});
  }
  if (mode === "delpl") {  // argv[1] = playlist persistentID (the playlist only, its tracks stay in the library)
    const pl = m.userPlaylists.whose({persistentID: argv[1]});
    if (pl.length) m.delete(pl[0]);
    return JSON.stringify({ok: true});
  }
  // mode "tracks": argv[1] = playlist persistentID or "" (whole library), argv[2] = only added in last N hours
  let tr;
  if (argv[1]) {
    const hit = m.playlists.whose({persistentID: argv[1]});
    if (!hit.length) throw new Error("playlist not found in Music");
    tr = hit[0].tracks;
  } else {
    tr = m.libraryPlaylists[0].tracks;
  }
  const hours = parseFloat(argv[2] || "0");
  if (hours > 0) tr = tr.whose({dateAdded: {">": new Date(Date.now() - hours * 3600e3)}});  // filtered inside Music
  const nm = tr.name(), ar = tr.artist(), lo = tr.location(), da = tr.dateAdded(), pid = tr.persistentID(), rt = tr.rating(), gn = tr.genre(), bp = tr.bpm();
  const out = [];
  for (let i = 0; i < nm.length; i++) {
    out.push({Name: nm[i] || "", Artist: ar[i] || "", Location: lo[i] ? String(lo[i]) : "",
              Added: da[i] ? da[i].toISOString() : "", PersistentID: pid[i], Rating: rt[i] || 0, Genre: gn[i] || "", Bpm: bp[i] || 0});
  }
  return JSON.stringify(out);
}
"""


def _osa(*args: str, timeout: int = 300):
    try:
        r = subprocess.run(["osascript", "-l", "JavaScript", "-e", _JXA, *args],
                           capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        sys.exit("The Music app can only be read on a Mac.")
    except subprocess.TimeoutExpired:
        sys.exit("The Music app did not answer in time.")
    if r.returncode != 0:
        msg = (r.stderr or "").strip()
        if "-1743" in msg or "not allowed" in msg.lower():
            msg = ("macOS blocked access to the Music app. Allow it in System Settings > Privacy & Security > "
                   "Automation (your terminal > Music), then try again.")
        sys.exit(msg or "could not read the Music app")
    return json.loads(r.stdout)


def list_playlists() -> dict:
    """{'playlists': [{id, name}]} sorted by name. Names only, so it is quick (about a second)."""
    d = _osa("playlists")
    d["playlists"].sort(key=lambda p: p["name"].lower())
    return d


def playlist_counts(ids: list[str]) -> dict[str, int | None]:
    """Track count per playlist id ("" = the whole library); None when Music would not say."""
    return _osa("counts", json.dumps(ids))


def read_page(playlist_id: str | None, offset: int = 0, limit: int = 100) -> tuple[list[dict], int]:
    """One page of a playlist (or the library), newest added first: (tracks with a file on this Mac, tracks in the playlist).
    Always read from Music, nothing is kept between calls, so the page is never outdated."""
    d = _osa("page", playlist_id or "", str(offset), str(limit), timeout=600)
    return [t for t in d["items"] if t["Location"]], d["total"]


def read_tracks(playlist_id: str | None = None, hours: float | None = None) -> list[dict[str, str]]:
    """Tracks of a playlist (or the library when no id), optionally only those added in the last
    `hours` (filtered inside Music, so a "last 7 days" read never touches the rest of the library).
    Tracks without a file on this Mac are dropped."""
    return [t for t in _osa("tracks", playlist_id or "", str(hours or 0)) if t["Location"]]


def filter_added(entries: list[dict], hours: float | None, now: datetime | None = None) -> list[dict]:
    """Keep entries added within the last `hours`. Always newest first (entries without a date last)."""
    if not hours:
        return sorted(entries, key=lambda e: e.get("Added") or "", reverse=True)
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    keep = [e for e in entries if e.get("Added") and
            datetime.fromisoformat(e["Added"].replace("Z", "+00:00")) >= cutoff]
    return sorted(keep, key=lambda e: e["Added"], reverse=True)


def entries(playlist_id: str | None, hours: float | None = None) -> list[dict[str, str]]:
    return filter_added(read_tracks(playlist_id, hours), hours)


def read_genres() -> list[tuple]:
    """Every library track as (index, persistentID, genre, name, artist). Only for the genre tool."""
    return [tuple(r) for r in _osa("genres")]


def set_genres(changes: list[tuple]) -> dict:
    """changes: (index, persistentID, expected old genre, new genre). Tracks whose genre is no longer
    the expected one are skipped. Returns {'done': n, 'skipped': [ids]}."""
    done, skipped = 0, []
    for i in range(0, len(changes), 400):
        r = _osa("setgenres", json.dumps(changes[i:i + 400]))
        done += r["done"]; skipped += r["skipped"]
    return {"done": done, "skipped": skipped}


def set_rating(track_id: str, stars: float) -> int:
    """Set a track's rating in Music (0 = none, 5 = five stars, halves allowed). Returns the stored 0..100 value."""
    value = max(0, min(100, int(round(float(stars) * 2)) * 10))
    return _osa("rate", track_id, str(value))["rating"]


def playlist_tree() -> list[dict]:
    """All playlists and folders: [{id, name, parent ('' = top level), folder, add}], tree order is up to the caller."""
    return _osa("tree", timeout=600)["playlists"]


def playlist_genres(playlist_ids: list[str]) -> dict:
    """{'lib': {genre field: tracks}, 'pl': {playlist id: {genre field: tracks}}}: one pass over the given playlists."""
    return _osa("plgenres", json.dumps(playlist_ids), timeout=900)


def track_playlists(track_id: str) -> list[str]:
    """Persistent IDs of every playlist that already holds the track."""
    return _osa("member", track_id)["ids"]


def remove_from_playlist(track_id: str, playlist_id: str) -> str:
    """Take a track out of one normal playlist (never from the library). 'removed' or 'absent'."""
    return _osa("unplay", track_id, playlist_id)["status"]


def add_to_playlist(track_id: str, playlist_id: str) -> str:
    """Add a library track to a normal playlist. 'added' or 'exists' (already in it, nothing done)."""
    return _osa("addto", track_id, playlist_id)["status"]


def import_files(paths: list[str], playlist_name: str) -> dict:
    """Add files to the Music library and to the normal playlist `playlist_name` (made if missing).
    {playlist_id, made, results: [{path, id} | {path, error}]}"""
    return _osa("import", json.dumps(paths), playlist_name, timeout=600)


def library_signatures() -> list[dict]:
    """[{name, artist, seconds, id}] for every track in the library (for duplicate checks)."""
    d = _osa("libsig", timeout=300)
    return [{"name": n or "", "artist": a or "", "seconds": round(t or 0), "id": i}
            for n, a, t, i in zip(d["name"], d["artist"], d["duration"], d["id"])]


def create_playlist(name: str, track_ids: list[str]) -> dict:
    """{'status': 'made', 'id', 'added'} or {'status': 'exists'} when a playlist of that name is there."""
    return _osa("newpl", name, json.dumps(track_ids), timeout=900)


def delete_playlist(playlist_id: str) -> None:
    _osa("delpl", playlist_id)
