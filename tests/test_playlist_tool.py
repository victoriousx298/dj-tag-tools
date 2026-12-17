import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import playlist_tool as pt  # noqa: E402


class Parse(unittest.TestCase):
    def test_lines(self):
        e = pt.parse_text("1. Wham! - Last Christmas\n02 Mariah Carey – All I Want For Christmas Is You\n"
                          "[03:12] Chris Rea - Driving Home\nSia\tSnowman\nFeliz Navidad by José Feliciano\n"
                          "just some words\nWham! - Last Christmas\n")
        self.assertEqual([(x["artist"], x["title"]) for x in e],
                         [("Wham!", "Last Christmas"), ("Mariah Carey", "All I Want For Christmas Is You"),
                          ("Chris Rea", "Driving Home"), ("Sia", "Snowman"), ("José Feliciano", "Feliz Navidad")])

    def test_table_with_headers(self):
        page = ("<table><tr><th>Platz</th><th>Titel</th><th>Interpret:in</th></tr>"
                + "".join(f"<tr><td>{i}</td><td>Song {i}</td><td>Band {i}</td></tr>" for i in range(1, 5)) + "</table>")
        self.assertEqual(pt.parse_page(page)[0], {"artist": "Band 1", "title": "Song 1"})
        self.assertEqual(len(pt.parse_page(page)), 4)

    def test_json_ld(self):
        page = '<script type="application/ld+json">{"@type":"MusicPlaylist","track":[' + ",".join(
            f'{{"@type":"MusicRecording","name":"T{i}","byArtist":{{"name":"A{i}"}}}}' for i in range(3)) + "]}</script>"
        self.assertEqual(pt.parse_page(page), [{"artist": f"A{i}", "title": f"T{i}"} for i in range(3)])

    def test_text_page(self):
        page = "<ol>" + "".join(f"<li>{i}. Artist {i} - Track {i}</li>" for i in range(1, 5)) + "</ol>"
        self.assertEqual(pt.parse_page(page)[3], {"artist": "Artist 4", "title": "Track 4"})

    def test_url_check(self):
        with self.assertRaises(ValueError):
            pt.fetch("file:///etc/passwd")


class Create(unittest.TestCase):
    def test_create_public(self):
        calls = []
        with mock.patch.object(pt.sp, "_call", side_effect=lambda m, p, b=None: calls.append((m, p, b)) or {"id": "PL"}), \
             mock.patch.object(pt.sp, "add", side_effect=lambda pid, u: calls.append(("add", pid, u))):
            r = pt.create(" Xmas ", ["spotify:track:a", "spotify:track:a", "bad"])
        self.assertEqual(calls[0], ("POST", "/me/playlists", {"name": "Xmas", "public": True, "description": ""}))
        self.assertEqual(calls[1], ("add", "PL", ["spotify:track:a"]))
        self.assertEqual(r["url"], "https://open.spotify.com/playlist/PL")
        with self.assertRaises(ValueError):
            pt.create("", ["spotify:track:a"])


if __name__ == "__main__":
    unittest.main()
