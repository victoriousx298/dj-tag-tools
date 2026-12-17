import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lastfm_genre as lf


class FakeMB:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.ua = "test"
        self.genre_names = {"house", "techno", "electronic"}


def tags(*pairs):
    return {"toptags": {"tag": [{"name": n, "count": c} for n, c in pairs]}}


class LastfmTests(unittest.TestCase):
    def test_no_key_no_lookup(self):
        with mock.patch.dict(os.environ, {"LASTFM_API_KEY": ""}), mock.patch.object(lf.settings, "load", return_value={}):
            self.assertEqual(lf.lookup(FakeMB(), "A", "T"), [])

    def test_only_official_and_popular_tags(self):
        data = tags(("house", 100), ("seen live", 80), ("techno", 10), ("electronic", 40))
        with mock.patch.dict(os.environ, {"LASTFM_API_KEY": "k"}), mock.patch.object(lf, "_get", return_value=data):
            self.assertEqual(lf.lookup(FakeMB(), "A", "T"), [("house", 100), ("electronic", 40)])

    def test_falls_back_to_artist_tags_and_survives_errors(self):
        calls = []

        def fake(db, params, ua):
            calls.append(params["method"])
            return tags(("junk", 90)) if params["method"] == "track.getTopTags" else tags(("techno", 70))
        with mock.patch.dict(os.environ, {"LASTFM_API_KEY": "k"}), mock.patch.object(lf, "_get", fake):
            self.assertEqual(lf.lookup(FakeMB(), "A", "T"), [("techno", 70)])
        self.assertEqual(calls, ["track.getTopTags", "artist.getTopTags"])
        with mock.patch.dict(os.environ, {"LASTFM_API_KEY": "k"}), mock.patch.object(lf, "_get", side_effect=OSError("x")):
            self.assertEqual(lf.lookup(FakeMB(), "A", "T"), [])


if __name__ == "__main__":
    unittest.main()
