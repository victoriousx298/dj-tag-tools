"""Old tag values of every Track Editor write, so a write can be refused or undone.

snapshot() is taken at preview time; if a tag that is about to be written differs by then, the file was changed by
someone else and is left alone. Each write is recorded in history/ BEFORE the first file is touched (old values and
the intended new ones), so it can be undone even after a crash. Undo only restores a tag that still holds what was
written: a newer edit is never overwritten.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent / "history"
KEEP = 50   # newest writes kept
FRAMES = {"bpm": "TBPM", "year": "TDRC", "genre": "TCON", "artist": "TPE1", "title": "TIT2", "album": "TALB"}


def snapshot(path) -> Optional[dict]:
    """{frame: [texts] or None} for the frames the tool writes; None if the file cannot be read."""
    from mutagen.id3 import ID3, ID3NoHeaderError
    try:
        if not Path(path).is_file():
            return None
        tags = ID3(str(path))
    except ID3NoHeaderError:
        return {f: None for f in FRAMES.values()}
    except Exception:
        return None
    out = {}
    for name in FRAMES.values():
        frame = tags.get(name)
        out[name] = [str(t) for t in frame.text] if frame else None
    return out


def changed(before: Optional[dict], path, frames) -> bool:
    """Has any of these frames changed since `before` was taken?"""
    now = snapshot(path)
    return before is None or now is None or any(now[f] != before[f] for f in frames)


def _restore(path: str, values: dict) -> None:
    from mutagen.id3 import ID3, ID3NoHeaderError, Frames
    try:
        tags = ID3(path)
        version = tags.version[1] if tags.version[1] in (3, 4) else 3
    except ID3NoHeaderError:
        tags, version = ID3(), 3
    for name, texts in values.items():
        if texts is None:
            tags.delall(name)
        else:
            tags.setall(name, [Frames[name](encoding=3 if version == 4 else 1, text=texts)])
    tags.save(path, v2_version=version)


def _save(entry: dict) -> None:
    ROOT.mkdir(exist_ok=True)
    target = ROOT / f"{entry['id']}.json"
    tmp = target.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)


def begin(name: str, planned: dict) -> Optional[dict]:
    """planned = {path: {frame: [new texts] or None}}. Saves the old values before anything is written."""
    files = []
    for path, new in planned.items():
        old = snapshot(path)
        if old is not None:
            files.append({"path": path, "before": {f: old[f] for f in new}, "after": new})
    if not files:
        return None
    now = datetime.now()
    entry = {"id": f"{now:%Y%m%d-%H%M%S-%f}-{secrets.token_hex(2)}", "time": f"{now:%Y-%m-%d %H:%M}",
             "name": name, "undone": False, "files": files}
    _save(entry)
    for old_file in sorted(ROOT.glob("*.json"))[:-KEEP]:
        old_file.unlink(missing_ok=True)
    return entry


def finish(entry: Optional[dict]) -> None:
    """Record what really is in the files now (a failed write keeps its old value)."""
    if not entry:
        return
    for item in entry["files"]:
        now = snapshot(item["path"])
        if now is not None:
            item["after"] = {f: now[f] for f in item["before"]}
    entry["files"] = [i for i in entry["files"] if i["after"] != i["before"]]
    if entry["files"]:
        _save(entry)
    else:
        (ROOT / f"{entry['id']}.json").unlink(missing_ok=True)


def _load(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def last() -> Optional[dict]:
    """The newest write that has not been undone."""
    if not ROOT.is_dir():
        return None
    for path in sorted(ROOT.glob("*.json"), reverse=True):
        entry = _load(path)
        if entry and not entry.get("undone"):
            return {"id": entry["id"], "time": entry["time"], "name": entry["name"], "files": len(entry["files"])}
    return None


def undo(entry_id: str) -> dict:
    """{'restored': n, 'skipped': [{file, why}]}. Raises ValueError for an unknown or already undone write."""
    newest = last()
    if not newest or newest["id"] != entry_id:
        raise ValueError("only the newest write can be undone")
    entry = _load(ROOT / f"{entry_id}.json")
    restored, skipped = 0, []
    for item in entry["files"]:
        path, before, after = item["path"], item["before"], item["after"]
        now = snapshot(path)
        if now is None:
            skipped.append({"file": Path(path).name, "why": "file is missing or unreadable"})
            continue
        todo = {f: v for f, v in before.items() if now[f] != v}
        if any(now[f] != after[f] for f in todo):
            skipped.append({"file": Path(path).name, "why": "changed again since that write"})
            continue
        if not todo:
            continue
        try:
            _restore(path, todo)
            check = snapshot(path)
            if check is None or any(check[f] != before[f] for f in todo):
                raise OSError("verification failed")
            restored += 1
        except Exception as e:
            skipped.append({"file": Path(path).name, "why": str(e)})
    entry["undone"] = True   # what was skipped is listed to the user; older writes become undoable again
    _save(entry)
    return {"restored": restored, "skipped": skipped}
