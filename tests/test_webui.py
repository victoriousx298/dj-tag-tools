import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_TMP = tempfile.mkdtemp()
os.environ.setdefault("DJ_TOOLS_SETTINGS", os.path.join(_TMP, "settings.json"))  # never touch a real settings.json
import settings
import webui


class WebUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        settings.save({"setup_done": True})
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), webui.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, method, path, headers=None, body=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        h = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        c.request(method, path, body=body, headers=h)
        r = c.getresponse(); return r.status, r.read()

    def test_index_and_config(self):
        self.assertEqual(self.req("GET", "/")[0], 200)
        s, b = self.req("GET", "/api/config"); self.assertEqual(s, 200); self.assertIn("backup_root", json.loads(b))

    def test_foreign_host_rejected(self):
        self.assertEqual(self.req("GET", "/", host="evil.example")[0], 403)

    def test_post_needs_header_and_same_origin(self):
        self.assertEqual(self.req("POST", "/api/preview?bpm=1", body=b"x")[0], 403)
        self.assertEqual(self.req("POST", "/api/preview?bpm=1", {"X-DJ-Tools": "1", "Origin": "https://evil.example"}, b"x")[0], 403)

    def test_needs_a_tool_selected(self):
        self.assertEqual(self.req("POST", "/api/preview?bpm=0&genre=0", {"X-DJ-Tools": "1"}, b"x")[0], 400)

    def test_bad_playlist_gives_error_job(self):
        s, b = self.req("POST", "/api/preview?genre=1", {"X-DJ-Tools": "1"}, b"Name\tArtist\nA\tB\n")
        jid = json.loads(b)["id"]
        import time
        for _ in range(50):
            j = json.loads(self.req("GET", "/api/job?id=" + jid)[1])
            if j["state"] != "running": break
            time.sleep(0.1)
        self.assertEqual(j["state"], "error"); self.assertIn("Location", j["error"])

    def test_first_run_redirects_to_setup_then_save_works(self):
        sf = settings.settings_file()
        sf.unlink()
        try:
            self.assertEqual(self.req("GET", "/")[0], 302)
            self.assertEqual(self.req("GET", "/setup")[0], 200)
            h = {"X-DJ-Tools": "1"}
            self.assertEqual(self.req("POST", "/api/setup/save", h, json.dumps({"music_folder": "/nope/x"}).encode())[0], 400)
            folder = tempfile.mkdtemp()
            s, _ = self.req("POST", "/api/setup/save", h, json.dumps({"music_folder": folder, "contact": "a@b.c"}).encode())
            self.assertEqual(s, 200)
            self.assertEqual(self.req("GET", "/")[0], 200)
            self.assertEqual(json.loads(self.req("GET", "/api/setup")[1])["music_folder"], folder)
            self.assertEqual(webui.convert_web.DEFAULT_FOLDER, Path(folder))
        finally:
            settings.save({"setup_done": True})

    def test_music_added_filter(self):
        from datetime import datetime, timezone
        import music_app
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        rows = [{"Name": "old", "Added": "2026-11-01T10:00:00.000Z"}, {"Name": "new", "Added": "2026-12-10T10:00:00.000Z"},
                {"Name": "week", "Added": "2026-12-05T10:00:00.000Z"}, {"Name": "nodate", "Added": ""}]
        self.assertEqual([r["Name"] for r in music_app.filter_added(rows, 24, now)], ["new"])
        self.assertEqual([r["Name"] for r in music_app.filter_added(rows, 168, now)], ["new", "week"])
        self.assertEqual(sorted(r["Name"] for r in music_app.filter_added(rows, None, now)), sorted(r["Name"] for r in rows))
        self.assertEqual(music_app.filter_added(rows, None, now), sorted(rows, key=lambda e: e.get("Added") or "", reverse=True))

    def test_music_preview_uses_music_app(self):
        import time
        from unittest import mock
        with mock.patch.object(webui.music_app, "read_page", return_value=([], 0)) as m:
            s, b = self.req("POST", "/api/preview?bpm=1&source=music&mplaylist=ABC", {"X-DJ-Tools": "1"}, b"")
            jid = json.loads(b)["id"]
            for _ in range(50):
                j = json.loads(self.req("GET", "/api/job?id=" + jid)[1])
                if j["state"] != "running": break
                time.sleep(0.1)
        m.assert_called_once_with("ABC", 0, 100)
        self.assertEqual(j["state"], "error"); self.assertIn("no tracks", j["error"])

    def test_music_pages_load_more(self):
        import time
        from unittest import mock
        def entry(n): return {"Name": f"t{n}", "Artist": "a", "Location": "", "Added": f"2026-01-{n:02d}T00:00:00Z", "PersistentID": f"P{n}"}
        pages = {0: ([entry(3), entry(2)], 3), 2: ([entry(1)], 3)}
        with mock.patch.object(webui.music_app, "read_page", side_effect=lambda pl, off, lim: pages[off]), mock.patch.object(webui, "PAGE_SIZE", 100):
            s, b = self.req("POST", "/api/preview?cleanup=1&source=music&mplaylist=ABC", {"X-DJ-Tools": "1"}, b"")
            jid = json.loads(b)["id"]
            def wait(cond):
                for _ in range(100):
                    j = json.loads(self.req("GET", "/api/job?id=" + jid)[1])
                    if cond(j): return j
                    time.sleep(0.1)
                return j
            j = wait(lambda j: j["state"] != "running")
            self.assertEqual((j["state"], len(j["rows"]), j["src_total"], j["src_loaded"]), ("ready", 2, 3, 3))   # the page is clamped to the playlist size
            webui.JOBS[jid].src_loaded = 2   # pretend the first page was shorter than the playlist
            self.assertEqual(self.req("POST", "/api/more?id=" + jid, {"X-DJ-Tools": "1"}, b"")[0], 200)
            j = wait(lambda j: not j["more_running"] and len(j["rows"]) == 3)
            self.assertEqual([r["index"] for r in j["rows"]], [1, 2, 3])
            self.assertEqual(self.req("POST", "/api/more?id=" + jid, {"X-DJ-Tools": "1"}, b"")[0], 409)

    def test_genre_cleanup_logic(self):
        import genre_clean
        rows = [(0, "a", "Hip-Hop, Trap", "t1", "x"), (1, "b", "Hip Hop, trap, Bass", "t2", "y"),
                (2, "c", "Hip Hop", "t3", "z"), (3, "d", "", "t4", "w")]
        s = genre_clean.scan(rows)
        by = {g["name"]: g for g in s["genres"]}
        self.assertEqual(s["untagged"], 1)
        self.assertEqual(by["Hip-Hop"]["suggest"], "Hip Hop"); self.assertEqual(by["Hip Hop"]["suggest"], "")
        self.assertEqual(by["trap"]["suggest"], "Trap")
        ch = genre_clean.plan(rows, {"Hip-Hop": "Hip Hop", "trap": "Trap", "Bass": ""})
        self.assertEqual([(c[0], c[3]) for c in ch], [(0, "Hip Hop, Trap"), (1, "Hip Hop, Trap")])
        ru = genre_clean.scan([(0, "e", "Электроника", "t", "x"), (1, "f", "Классика, ?", "t", "y"), (2, "g", "www.a.ru", "t", "z")])
        self.assertTrue(all(g["suggest"] == "" for g in ru["genres"]))
        self.assertEqual(genre_clean.apply_mapping("A, B", {"A": "B, C"}), "B, C")

    def test_genre_apply_needs_scan_and_writes_via_music(self):
        from unittest import mock
        webui.GENRE_ROWS.clear()
        self.assertEqual(self.req("POST", "/api/genretool/preview", {"X-DJ-Tools": "1"}, b"{}")[0], 400)
        webui.GENRE_ROWS["rows"] = [(0, "a", "Hip-Hop", "t", "x")]
        body = json.dumps({"map": {"Hip-Hop": "Hip Hop"}}).encode()
        with mock.patch.object(webui, "BACKUP_ROOT", Path(tempfile.mkdtemp())), \
             mock.patch.object(webui.music_app, "set_genres", return_value={"done": 1, "skipped": []}) as sg:
            s, b = self.req("POST", "/api/genretool/apply", {"X-DJ-Tools": "1"}, body)
            self.assertEqual(s, 200); self.assertEqual(json.loads(b)["changed"], 1)
            sg.assert_called_once_with([(0, "a", "Hip-Hop", "Hip Hop")])

    def test_import_audio_route_streams_with_ranges(self):
        d = Path(tempfile.mkdtemp()); f = d / "a.mp3"; f.write_bytes(bytes(range(200)))
        txt = d / "n.txt"; txt.write_text("x")
        job = webui.convert_web.CJob(d, False)
        job.rows = [{"path": str(f)}, {"path": str(txt)}]
        webui.convert_web.JOBS[job.id] = job
        s, b = self.req("GET", f"/api/convert/audio?id={job.id}&row=0")
        self.assertEqual((s, len(b)), (200, 200))
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        c.request("GET", f"/api/convert/audio?id={job.id}&row=0", headers={"Host": f"127.0.0.1:{self.port}", "Range": "bytes=10-19"})
        r = c.getresponse(); body = r.read()
        self.assertEqual((r.status, body, r.getheader("Content-Range")), (206, bytes(range(10, 20)), "bytes 10-19/200"))
        self.assertEqual(self.req("GET", f"/api/convert/audio?id={job.id}&row=1")[0], 404)   # not an audio file
        self.assertEqual(self.req("GET", f"/api/convert/audio?id={job.id}&row=9")[0], 404)
        self.assertEqual(self.req("GET", f"/api/convert/audio?id={job.id}")[0], 404)         # no row given

    def test_import_missing_file_is_reported_not_a_crash(self):
        import convert_tool as ct
        d = Path(tempfile.mkdtemp())
        a, b = d / "Old A.mp3", d / "Test - Song.mp3"
        a.write_bytes(b"x"); b.write_bytes(b"x")   # a's target name already exists, and a vanishes after the scan
        rows = [dict(id=0, kind="mp3", name=a.name, path=str(a), rel=a.name, artist="Test", title="Song", year="", error="", bitrate=320000),
                dict(id=1, kind="mp3", name=b.name, path=str(b), rel=b.name, artist="Test", title="Song", year="", error="", bitrate=320000)]
        a.unlink()
        p = {x["id"]: x for x in ct.plan(rows, {})}          # used to raise FileNotFoundError (samefile) -> "Load failed"
        self.assertEqual(p[0]["action"], "SKIP"); self.assertIn("not found", p[0]["note"])
        res, _ = ct.apply(rows, {}, {0, 1}, d / "bk")
        self.assertEqual([(r["id"], r["result"]) for r in res if r["id"] == 0], [(0, "not found")])

    def test_import_delete_moves_to_trash(self):
        from unittest import mock
        d = Path(tempfile.mkdtemp()); f = d / "a.mp3"; f.write_bytes(b"x")
        job = webui.convert_web.CJob(d, False); job.state = "ready"
        job.rows = [{"id": 0, "path": str(f)}]
        webui.convert_web.JOBS[job.id] = job
        with mock.patch.object(webui.convert_web.ct, "trash") as tr:
            s, b = self.req("POST", f"/api/convert/delete?id={job.id}", {"X-DJ-Tools": "1"}, json.dumps({"rows": [0, 7]}).encode())
        self.assertEqual(s, 200); j = json.loads(b)
        self.assertEqual(j["deleted"], [0]); self.assertEqual(len(j["failed"]), 1)
        tr.assert_called_once(); self.assertTrue(job.rows[0]["deleted"])

    def test_live_status_while_analysing(self):
        import genre_suggest as gs
        job = webui.Job("x", {"bpm": False, "genre": True, "year": False, "cleanup": False, "overwrite": False, "quality": False})
        job.entries = [{"Name": f"T{i}", "Artist": "A", "Location": ""} for i in range(3)]
        job.genre_rows = [gs.Row(1, "", None, "A", "T0"), gs.Row(2, "", None, "A", "T1")]
        job.genre_rows[0].action = "NONE"            # finished; the second row is being looked up (action ""), the third not started
        d = job.to_json()
        self.assertEqual([r["wait"] for r in d["rows"]], [{}, {"genre": "working"}, {"genre": "waiting"}])
        job.state = "ready"
        self.assertTrue(all(r["wait"] == {} for r in job.to_json()["rows"]))

    def test_music_rating_and_add_to_playlist(self):
        from unittest import mock
        import music_app
        with mock.patch.object(music_app, "_osa", return_value={"rating": 80}) as o:
            self.assertEqual(music_app.set_rating("ABC", 4), 80); o.assert_called_with("rate", "ABC", "80")
            music_app.set_rating("ABC", 3.5); o.assert_called_with("rate", "ABC", "70")
            music_app.set_rating("ABC", 9); o.assert_called_with("rate", "ABC", "100")   # clamped
        h = {"X-DJ-Tools": "1"}
        with mock.patch.object(webui.music_app, "set_rating", return_value=60) as sr, \
             mock.patch.object(webui.music_app, "add_to_playlist", return_value="exists") as ap:
            s, b = self.req("POST", "/api/music/rating", h, json.dumps({"track": "T", "stars": 3}).encode())
            self.assertEqual((s, json.loads(b)["rating"]), (200, 60)); sr.assert_called_once_with("T", 3)
            s, b = self.req("POST", "/api/music/addtoplaylist", h, json.dumps({"track": "T", "playlist": "P"}).encode())
            self.assertEqual((s, json.loads(b)["status"]), (200, "exists")); ap.assert_called_once_with("T", "P")
            self.assertEqual(self.req("POST", "/api/music/rating", h, b"{}")[0], 400)
            with mock.patch.object(webui.music_app, "remove_from_playlist", return_value="removed") as rp:
                s, b = self.req("POST", "/api/music/removefromplaylist", h, json.dumps({"track": "T", "playlist": "P"}).encode())
                self.assertEqual((s, json.loads(b)["status"]), (200, "removed")); rp.assert_called_once_with("T", "P")
        self.assertEqual(self.req("POST", "/api/music/rating", None, b"{}")[0], 403)   # needs the tool header

    def test_music_tree_and_membership(self):
        from unittest import mock
        tree = [{"id": "F", "name": "Folder", "parent": "", "folder": True, "add": False},
                {"id": "P", "name": "Pl", "parent": "F", "folder": False, "add": True}]
        webui.MUSIC_CACHE.pop("tree", None)
        with mock.patch.object(webui.music_app, "playlist_tree", return_value=tree) as pt, \
             mock.patch.object(webui.music_app, "track_playlists", return_value=["P"]) as tp:
            s, b = self.req("GET", "/api/music/tree", {}, None)
            self.assertEqual((s, json.loads(b)["playlists"][1]["parent"]), (200, "F"))
            self.req("GET", "/api/music/tree", {}, None); pt.assert_called_once()   # second call is cached
            s, b = self.req("GET", "/api/music/membership?track=T1", {}, None)
            self.assertEqual((s, json.loads(b)["ids"]), (200, ["P"])); tp.assert_called_once_with("T1")
        webui.MUSIC_CACHE.pop("tree", None)

    def test_backup_is_optional(self):
        import tempfile, tagio
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp3"; f.write_bytes(b"x")
            row = type("R", (), {"path": str(f), "result": ""})()
            wrote = []
            run = lambda bdir: tagio.apply_with_backup([row], bdir, lambda r: True, lambda r: wrote.append(1), lambda r: None, lambda r: "")
            self.assertEqual(run(None), (1, 0)); self.assertEqual(list(Path(d).glob("bk*")), [])   # no backup
            self.assertEqual(run(Path(d) / "bk"), (1, 0))
            self.assertEqual((Path(d) / "bk" / "0001_a.mp3").read_bytes(), b"x"); self.assertTrue((Path(d) / "bk" / "manifest.csv").exists())
            self.assertEqual(len(wrote), 2)

    def test_playlist_suggestions_only_from_allowed_playlists(self):
        import playlist_suggest as ps
        tree = [{"id": "C", "name": "*Club", "parent": "", "folder": True, "add": False},
                {"id": "M", "name": "Other", "parent": "", "folder": True, "add": False},
                {"id": "F", "name": "Future Bass", "parent": "C", "folder": True, "add": False},
                {"id": "A", "name": "*2 Drops", "parent": "F", "folder": False, "add": True},
                {"id": "B", "name": "*2 Future Bass Pop", "parent": "C", "folder": False, "add": True},
                {"id": "S", "name": "Smart Future Bass", "parent": "C", "folder": False, "add": False},      # smart playlist
                {"id": "X", "name": "Future Bass outside", "parent": "M", "folder": False, "add": True}]     # wrong folder
        ps.mark_allowed(tree)
        self.assertEqual({p["id"] for p in tree if p["ok"]}, {"A", "B"})
        raw = {"lib": {"Future Bass, Trap": 8, "Trap": 2}, "pl": {"A": {"Future Bass, Trap": 4}, "B": {"Future Bass, Trap": 1}, "S": {"Future Bass, Trap": 8}, "X": {"Future Bass, Trap": 8}}}
        idx = ps.build_index(raw)
        s = ps.suggest(idx, tree, "Future Bass")
        self.assertEqual([(x["id"], x["why"], x["pct"]) for x in s], [("A", "learned", 50), ("B", "name", None)])   # B: too few tracks, found by name
        self.assertEqual(ps.suggest(idx, tree, ""), [])
        self.assertEqual([x["id"] for x in ps.suggest(None, tree, "Future Bass")], ["A", "B"])   # no index: names only (A via its folder)

    def test_waveform_peaks(self):
        import shutil, subprocess, tempfile, waveform
        from pathlib import Path
        if not waveform.ct.FFMPEG:
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "t.wav"
            subprocess.run([waveform.ct.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(f)], check=True)
            from unittest import mock
            waveform._cache.clear()
            p = waveform.get(f)
            self.assertEqual(len(p), waveform.BINS); self.assertGreater(max(p), 200)
            with mock.patch.object(waveform, "compute", side_effect=AssertionError("must come from memory")):
                self.assertEqual(waveform.get(f), p)   # second call: memory, no new analysis
            self.assertFalse(Path(waveform.__file__).with_name(".waveform_cache").exists())   # nothing is written to disk

    def test_wikipedia_genre_lookup(self):
        import wikipedia_genre as w
        song = ("{{Infobox song\n| name = Umbrella\n| artist = [[Rihanna]]\n"
                "| genre = {{hlist|[[Pop music|Pop]]|[[Hip hop music|hip hop]]|[[R&B]]<ref name=\"a\">x</ref>}}\n}}\nUmbrella is a song by Rihanna.")
        artist = "{{Infobox musical artist\n| name = Flume\n| genre = * [[Electronic music|Electronic]]\n* [[Future bass]]\n}}"
        self.assertEqual(w.parse_genres(w.infobox_params(song, ("song",))["genre"]), ["Pop", "Hip hop", "R&B"])
        self.assertEqual(w.parse_genres("[[Electropop]], [[dance-pop]]<br />[[Synth-pop]]{{efn|note}}"), ["Electropop", "Dance-pop", "Synth-pop"])
        self.assertEqual((w.clean_title("Umbrella (Remix)"), w.clean_title("Titanium (feat. Sia)"), w.clean_artist("Avicii feat. Aloe Blacc")), ("Umbrella", "Titanium", "Avicii"))

        def fake(pages):
            def fetch(params):
                if params.get("list") == "search":
                    return {"query": {"search": [{"title": t} for t in pages]}}
                return {"query": {"pages": [{"title": t, "revisions": [{"slots": {"main": {"content": c}}}]} for t, c in pages.items()]}}
            return fetch
        r = w.lookup("Rihanna", "Umbrella (Remix)", fake({"Umbrella (song)": song}))
        self.assertEqual((r["source"], r["genres"]), ("song", ["Pop", "Hip hop", "R&B"]))
        r = w.lookup("Flume", "Unknown Track", fake({"Flume (musician)": artist}))   # no song page: the artist's genres, flagged as such
        self.assertEqual((r["source"], r["genres"]), ("artist", ["Electronic", "Future bass"]))
        r = w.lookup("Nobody", "Nothing", fake({}))
        self.assertEqual((r["source"], r["genres"]), (None, []))


if __name__ == "__main__":
    unittest.main()
