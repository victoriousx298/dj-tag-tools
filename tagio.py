"""Shared helper: back up each file, write one kind of change, read it back."""
from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path
from typing import Callable, Iterable, Optional

import rekordbox_bpm_sync as bpm_tool


def apply_with_backup(rows: Iterable, backup_dir: Optional[Path], is_todo: Callable, writer: Callable,
                      verifier: Callable, describe: Callable) -> tuple[int, int]:
    """For each row where is_todo(row): copy the file to a NEW backup dir, call writer(row),
    then verifier(row) must return None (ok) or an error string. Sets row.result.

    A failure on one file is reported and never stops the others.
    """
    todo = [r for r in rows if is_todo(r)]
    if not todo:
        return 0, 0
    ok = failed = 0
    with bpm_tool.Backup(backup_dir) as bk:   # backup_dir=None: write without a backup
        for n, r in enumerate(todo, 1):
            src = Path(r.path)
            try:
                bk.save(src, n)
                writer(r)
                err = verifier(r)
                if err:
                    raise OSError(err)
                r.result = "ok"
                ok += 1
                print(f"  ok     {src.name}  ->  {describe(r)}")
            except Exception as e:
                r.result = f"FAILED: {e}"
                failed += 1
                print(f"  FAILED {src.name}: {e}", file=sys.stderr)
    return ok, failed
