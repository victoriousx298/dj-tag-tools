import sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import year_tool as y
import genre_suggest as g
from mutagen.id3 import ID3, TDRC

FAKE = b"\xff\xfb\x90\x00" + b"\x00" * 400


def entry(d, year="1970"):
    f = Path(d) / "a.mp3"; f.write_bytes(FAKE)
    t = ID3(); t.add(TDRC(encoding=3, text=[year])); t.save(str(f), v2_version=3)
    return {"Artist": "A", "Name": "T", "Location": f"file://localhost{f}"}


class Year1970(unittest.TestCase):
    def run_plan(self, mb_year, sp_year):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(y, "musicbrainz_year", return_value=(mb_year, "")), \
                mock.patch.object(y, "spotify_year", return_value=sp_year):
            return y.plan([entry(d)], None, None)[0]

    def test_default_1970_is_cleared_when_no_source_knows_the_year(self):
        r = self.run_plan(None, None)
        self.assertEqual((r.action, r.detail.startswith("clear 1970")), ("WRITE", True))

    def test_1970_kept_when_spotify_says_1970(self):
        self.assertEqual(self.run_plan(None, 1970).action, "SKIP")

    def test_1970_kept_when_musicbrainz_says_1970(self):
        r = self.run_plan(1970, None)
        self.assertEqual(r.action, "SKIP")

    def test_other_year_replaces_1970(self):
        r = self.run_plan(1985, None)
        self.assertEqual((r.action, r.proposed), ("WRITE", 1985))


class AutoWikipedia(unittest.TestCase):
    class MB:
        genre_names = set()
        def search_recordings(self, a, t): return []
        def artist_genres(self, n, i=""): return {}

    def run_plan(self, existing):
        with tempfile.TemporaryDirectory() as d:
            e = entry(d); f = Path(e["Location"].replace("file://localhost", ""))
            with mock.patch.object(g, "read_genre", return_value=(existing, None)), \
                    mock.patch("wikipedia_genre.lookup", return_value={"source": "song", "genres": ["Pop"], "page": "P", "url": "u"}) as w:
                return g.plan([e], self.MB())[0], w

    def test_empty_tag_and_no_musicbrainz_genres_looks_up_wikipedia(self):
        r, w = self.run_plan(None)
        self.assertTrue(w.called)
        self.assertEqual(r.wiki["genres"], ["Pop"])

    def test_existing_tag_is_not_looked_up(self):
        r, w = self.run_plan("House")
        self.assertFalse(w.called)


if __name__ == "__main__":
    unittest.main()
