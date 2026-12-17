import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_tmp = tempfile.mkdtemp()
os.environ.setdefault("DJ_TOOLS_SETTINGS", str(Path(_tmp) / "settings.json"))  # never touch a real settings.json

import queue_web  # noqa: E402
import spotify_client as sp  # noqa: E402
import track_match as tm  # noqa: E402


def T(uri, name, artists, seconds):
    return {"uri": uri, "name": name, "artists": artists, "seconds": seconds, "url": "", "cover": ""}


class PlaylistId(unittest.TestCase):
    def test_forms(self):
        for s in ("1lQ1BdN1ReY7hEFq10T6je", "spotify:playlist:1lQ1BdN1ReY7hEFq10T6je",
                  "https://open.spotify.com/playlist/1lQ1BdN1ReY7hEFq10T6je?si=cc1b446665234cc2"):
            self.assertEqual(sp.playlist_id(s), "1lQ1BdN1ReY7hEFq10T6je")

    def test_defaults(self):
        with mock.patch.object(sp.settings, "load", return_value={}):
            self.assertEqual(sp.playlists()["problem"], "0uAMRgzzQhfsM07tNna2NG")

    def test_login_url_needs_client_id(self):
        with mock.patch.object(sp, "client_id", return_value=""), self.assertRaises(sp.SpotifyError):
            sp.login_url(8765)
        with mock.patch.object(sp, "client_id", return_value="abc"):
            u = sp.login_url(8765)
        self.assertIn("code_challenge_method=S256", u)
        self.assertIn("redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Fspotify%2Fcallback", u)

    def test_two_login_clicks_both_valid(self):
        sp.SECRET_FILE = Path(tempfile.mkdtemp()) / "login.json"
        sp.TOKEN_FILE = Path(tempfile.mkdtemp()) / "token.json"
        with mock.patch.object(sp, "client_id", return_value="abc"):
            first = sp.urllib.parse.parse_qs(sp.urllib.parse.urlparse(sp.login_url(8765)).query)["state"][0]
            sp.login_url(8765)
            with mock.patch.object(sp, "_token_request", return_value={"access_token": "x", "refresh_token": "r", "expires_in": 3600}):
                sp.finish_login("code", first, 8765)
                sp.finish_login("code", first, 8765)   # reloaded callback: fine once logged in
        self.assertTrue(sp.logged_in())
        self.assertEqual(sp._verifier(first), sp._verifier(first))
        self.assertTrue(43 <= len(sp._verifier(first)) <= 128)
        sp.logout()


class Matching(unittest.TestCase):
    Q = [T("a", "Strobe", ["deadmau5"], 637), T("b", "Levels - Radio Edit", ["Avicii"], 200),
         T("c", "One More Time", ["Daft Punk"], 320), T("d", "Strobe - Radio Edit", ["deadmau5"], 200)]

    def test_exact_and_edits(self):
        m = tm.match_all([{"id": 0, "artist": "Avicii", "title": "Levels", "seconds": 201},
                          {"id": 1, "artist": "Daft Punk", "title": "One More Time (feat. Romanthony)", "seconds": 321},
                          {"id": 2, "artist": "deadmau5", "title": "Strobe", "seconds": 636}], self.Q)
        self.assertEqual((m[0]["uri"], m[0]["sure"]), ("b", True))
        self.assertEqual((m[1]["uri"], m[1]["sure"]), ("c", True))
        self.assertEqual(m[2]["uri"], "a")

    def test_unknown_file_has_no_match(self):
        m = tm.best({"artist": "Someone Else", "title": "Totally Different", "seconds": 180}, self.Q)
        self.assertEqual(m["uri"], "")

    def test_length_breaks_tie(self):
        m = tm.best({"artist": "deadmau5", "title": "Strobe (Radio Edit)", "seconds": 199}, self.Q)
        self.assertEqual(m["uri"], "d")

    def test_two_files_one_track_not_sure(self):
        m = tm.match_all([{"id": 0, "artist": "Avicii", "title": "Levels", "seconds": 200},
                          {"id": 1, "artist": "Avicii", "title": "Levels (Live)", "seconds": 260}], self.Q)
        self.assertTrue(m[0]["sure"])
        self.assertFalse(m[1]["sure"])


class Duplicates(unittest.TestCase):
    LIB = [{"name": "Levels", "artist": "Avicii", "seconds": 201, "id": "1"},
           {"name": "Levels (Skrillex Remix)", "artist": "Avicii", "seconds": 230, "id": "2"},
           {"name": "Wake Me Up", "artist": "Avicii", "seconds": 250, "id": "3"}]

    def test_library(self):
        ix = tm.LibraryIndex(self.LIB)
        hit = ix.find({"artist": "Avicii", "title": "Levels", "seconds": 200})
        self.assertEqual([(h["id"], h["kind"]) for h in hit], [("1", "same")])   # not the remix
        self.assertEqual(ix.find({"artist": "Avicii", "title": "Levels (Skrillex Remix)", "seconds": 231})[0]["id"], "2")
        self.assertEqual(ix.find({"artist": "Avicii", "title": "Wake Me Up", "seconds": 320}), [])   # other length: another version
        self.assertEqual(ix.find({"artist": "Someone", "title": "New Song", "seconds": 200}), [])

    def test_folder(self):
        d = tm.folder_dupes([{"id": 0, "artist": "Avicii", "title": "Levels", "seconds": 200},
                             {"id": 1, "artist": "Avicii", "title": "Levels", "seconds": 201},
                             {"id": 2, "artist": "Avicii", "title": "Levels (Skrillex Remix)", "seconds": 200}])
        self.assertEqual(d, {0: [1], 1: [0]})


class Moves(unittest.TestCase):
    def setUp(self):
        queue_web.RETRY_FILE = Path(tempfile.mkdtemp()) / "retry.json"
        self.pl = {"download": "D", "problem": "P", "downloaded": "X"}
        self.p1 = mock.patch.object(sp, "playlists", return_value=self.pl)
        self.p1.start()

    def tearDown(self):
        self.p1.stop()

    def test_move_and_undo(self):
        calls = []
        with mock.patch.object(sp, "move", side_effect=lambda u, to, frm: calls.append(("move", u, to, frm))), \
             mock.patch.object(sp, "add", side_effect=lambda p, u: calls.append(("add", p, u))), \
             mock.patch.object(sp, "remove", side_effect=lambda p, u: calls.append(("remove", p, u))):
            queue_web.retry_add([T("r", "R", ["x"], 1)])
            moved = queue_web.move([{"uri": "a", "from": "download"}, {"uri": "r", "from": "retry", **T("r", "R", ["x"], 1)}],
                                   [{"uri": "b", "from": "download"}])
            self.assertIn(("move", ["a", "r"], "X", ["D", "P"]), calls)
            self.assertIn(("move", ["b"], "P", ["D"]), calls)
            self.assertEqual(queue_web.retry_list(), [])
            calls.clear()
            queue_web.undo(moved["downloaded"], moved["problem"])
            self.assertIn(("remove", "X", ["a", "r"]), calls)
            self.assertIn(("add", "D", ["a", "b"]), calls)
            self.assertIn(("add", "P", ["r"]), calls)
            self.assertEqual([t["uri"] for t in queue_web.retry_list()], ["r"])

    def test_queue_includes_retry_only_while_on_problem(self):
        queue_web.retry_add([T("p1", "P1", ["x"], 1), T("gone", "G", ["x"], 1)])
        data = {"D": [T("d1", "D1", ["y"], 2)], "P": [T("p1", "P1", ["x"], 1)]}
        with mock.patch.object(sp, "playlist_tracks", side_effect=lambda pid: data[pid]):
            q = queue_web.queue(force=True)
        self.assertEqual([(t["uri"], t["from"]) for t in q["queue"]], [("d1", "download"), ("p1", "retry")])
        self.assertEqual([t["uri"] for t in queue_web.retry_list()], ["p1"])

    def test_problem_tracks_are_candidates_and_move(self):
        data = {"D": [T("d1", "D1", ["y"], 2)], "P": [T("k", "Gut Genug", ["KITSCHKRIEG"], 180)]}
        with mock.patch.object(sp, "playlist_tracks", side_effect=lambda pid: data[pid]):
            q = queue_web.queue(force=True)
        self.assertEqual([(t["uri"], t["from"]) for t in q["candidates"]], [("d1", "download"), ("k", "problem")])
        self.assertEqual([t["uri"] for t in q["queue"]], ["d1"])
        calls = []
        with mock.patch.object(sp, "move", side_effect=lambda u, to, frm: calls.append((u, to, frm))):
            moved = queue_web.move([{"uri": "k", "from": "problem"}], [{"uri": "k2", "from": "problem"}])
        self.assertEqual(calls, [(["k"], "X", ["D", "P"])])   # k2 is on Problem already: not touched
        self.assertEqual(moved["problem"], [])
        calls = []
        with mock.patch.object(sp, "add", side_effect=lambda p, u: calls.append(("add", p, u))), \
             mock.patch.object(sp, "remove", side_effect=lambda p, u: calls.append(("remove", p, u))):
            queue_web.undo(moved["downloaded"], moved["problem"])
        self.assertEqual(calls, [("remove", "X", ["k"]), ("add", "P", ["k"])])

    def test_music_playlist_name(self):
        self.assertEqual(queue_web.music_playlist_name(date(2026, 12, 7)), "2026_12_07_Import")


class SpotifyMove(unittest.TestCase):
    def test_move_skips_existing(self):
        calls = []
        with mock.patch.object(sp, "playlist_tracks", return_value=[T("a", "", [], 0)]), \
             mock.patch.object(sp, "_call", side_effect=lambda m, p, b=None: calls.append((m, p, b)) or {}):
            sp.move(["a", "b"], "X", ["D", "P"])
        self.assertEqual(calls[0], ("POST", "/playlists/X/items", {"uris": ["b"]}))
        self.assertEqual(calls[1], ("DELETE", "/playlists/D/items", {"items": [{"uri": "a"}, {"uri": "b"}]}))
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
