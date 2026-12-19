import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJ_TOOLS_SETTINGS", os.path.join(tempfile.mkdtemp(), "settings.json"))  # never touch a real settings.json
import numpy as np
from mutagen.id3 import ID3, TBPM, TIT2, TPE1

import artist_genres
import history
import quality_tool
import tag_cleanup
import webui


def mp3(folder, name, **frames):
    path = Path(folder) / name
    path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 413)
    tags = ID3()
    for cls, key in ((TIT2, "title"), (TPE1, "artist"), (TBPM, "bpm")):
        if key in frames:
            tags.add(cls(encoding=3, text=[frames[key]]))
    tags.save(path)
    return str(path)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old_root, history.ROOT = history.ROOT, Path(self.dir) / "history"
        self.addCleanup(setattr, history, "ROOT", self.old_root)

    def write(self, path, planned, **frames):
        entry = history.begin("test", {path: planned})
        tags = ID3(path)
        for cls, key in ((TIT2, "title"), (TBPM, "bpm")):
            if key in frames:
                tags.setall(cls.__name__, [cls(encoding=3, text=[frames[key]])])
        tags.save(path)
        history.finish(entry)
        return entry

    def test_undo_restores_old_values_and_removes_new_frames(self):
        p = mp3(self.dir, "a.mp3", title="Old")
        e = self.write(p, {"TIT2": ["New"], "TBPM": ["128"]}, title="New", bpm="128")
        self.assertEqual(history.last()["files"], 1)
        self.assertEqual(history.undo(e["id"]), {"restored": 1, "skipped": []})
        self.assertEqual(str(ID3(p)["TIT2"]), "Old")
        self.assertNotIn("TBPM", ID3(p))
        self.assertIsNone(history.last())

    def test_undo_leaves_a_newer_edit_alone(self):
        p = mp3(self.dir, "a.mp3", title="Old")
        e = self.write(p, {"TIT2": ["New"]}, title="New")
        tags = ID3(p); tags.setall("TIT2", [TIT2(encoding=3, text=["Mine"])]); tags.save(p)
        res = history.undo(e["id"])
        self.assertEqual(res["restored"], 0)
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(str(ID3(p)["TIT2"]), "Mine")

    def test_undo_works_after_a_crash_before_finish(self):
        p = mp3(self.dir, "a.mp3", title="Old")
        e = history.begin("test", {p: {"TIT2": ["New"]}})
        tags = ID3(p); tags.setall("TIT2", [TIT2(encoding=3, text=["New"])]); tags.save(p)
        self.assertEqual(history.undo(e["id"])["restored"], 1)
        self.assertEqual(str(ID3(p)["TIT2"]), "Old")

    def test_changed_looks_only_at_the_frames_to_be_written(self):
        p = mp3(self.dir, "a.mp3", title="Old")
        before = history.snapshot(p)
        tags = ID3(p); tags.add(TBPM(encoding=3, text=["120"])); tags.save(p)
        self.assertFalse(history.changed(before, p, ["TIT2"]))
        self.assertTrue(history.changed(before, p, ["TBPM"]))

    def test_apply_skips_a_file_changed_since_the_preview(self):
        a, b = mp3(self.dir, "a.mp3", title="x  y"), mp3(self.dir, "b.mp3", title="x  y")
        job = webui.Job("t.txt", {"bpm": False, "genre": False, "year": False, "cleanup": True, "overwrite": False, "quality": False})
        for p in (a, b):
            job.snaps[p] = history.snapshot(p)
        job.clean_rows = tag_cleanup.plan([{"Location": a}, {"Location": b}])
        job.entries = [{}, {}]
        tags = ID3(a); tags.setall("TIT2", [TIT2(encoding=3, text=["edited elsewhere"])]); tags.save(a)
        webui.run_apply(job, {"backup": False, "cleanup": {1: {"title"}, 2: {"title"}}, "bpm": set(), "year": set(),
                              "genre": {}, "bpm_set": {}, "year_set": {}})
        self.assertEqual(job.state, "done")
        self.assertEqual(job.stale, ["a.mp3"])
        self.assertEqual(str(ID3(a)["TIT2"]), "edited elsewhere")
        self.assertEqual(str(ID3(b)["TIT2"]), "x y")
        self.assertEqual(history.last()["files"], 1)


class TruncatedTitleTests(unittest.TestCase):
    def test_completed_from_the_file_name(self):
        full = "Vendetta (Original Extended Club Mix)"
        self.assertEqual(tag_cleanup.complete_truncated(full[:30], "Stephan Bodzin - " + full), full)

    def test_left_alone(self):
        self.assertIsNone(tag_cleanup.complete_truncated("Short", "A - Short (Remix)"))
        self.assertIsNone(tag_cleanup.complete_truncated("x" * 30, "A - something else entirely, much longer"))
        self.assertIsNone(tag_cleanup.complete_truncated("x" * 29, "A - " + "x" * 35))   # not cut at a space
        self.assertIsNone(tag_cleanup.complete_truncated("x" * 30, "A - " + "x" * 30 + " (1)"))


class ArtistGenreTests(unittest.TestCase):
    def test_needs_two_songs_and_seventy_percent(self):
        rows = [(1, "a", "House", "One", "DJ X"), (2, "b", "House, Disco", "Two", "DJ X"),
                (3, "c", "House", "One (Remix)", "DJ X"), (4, "d", "Techno", "Three", "DJ X"), (5, "e", "House", "Four", "DJ X")]
        idx = artist_genres.build(rows)
        self.assertEqual(artist_genres.suggest(idx, "DJ X", "New"), [{"genre": "House", "count": 3, "of": 4}])
        self.assertEqual(artist_genres.suggest(idx, "DJ X", "New", "House"), [])
        self.assertEqual(artist_genres.suggest(idx, "Unknown Artist", "New"), [])


class ArtistGenreLimitTests(unittest.TestCase):
    def test_only_the_three_most_used(self):
        rows = [(i, str(i), "A, B, C, D" if i < 3 else "B, C, D", f"Song {i}", "DJ Y") for i in range(4)]
        got = artist_genres.suggest(artist_genres.build(rows), "DJ Y", "New")
        self.assertEqual([g["genre"] for g in got], ["B", "C", "D"])


class QualityTests(unittest.TestCase):
    def noise(self, tilt=0.0, cut=None):
        n = quality_tool.RATE * 10
        f = np.fft.rfftfreq(n, 1 / quality_tool.RATE)
        sp = np.fft.rfft(np.random.default_rng(1).standard_normal(n)) * 10 ** (-tilt * np.maximum(f - 1000, 0) / 20000)
        if cut:
            sp[f > cut] = 0
        return (np.fft.irfft(sp, n) * 0.1).astype(np.float32)

    def test_clear_edge(self):
        hz, hard = quality_tool.measure(self.noise(cut=16000))
        self.assertTrue(hard)
        self.assertAlmostEqual(hz, 16000, delta=300)

    def test_natural_fade_is_no_verdict(self):
        self.assertFalse(quality_tool.measure(self.noise(tilt=3))[1])

    def test_flat_spectrum_is_full(self):
        self.assertGreater(quality_tool.measure(self.noise())[0], 21000)


if __name__ == "__main__":
    unittest.main()
