"""Gig database: made-up histories, calendar events and library."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gigs


def history(hid, start, n, step=240, name=None, gap_at=None, gap=0, added="2025-01-01", artist="Artist"):
    """n plays, `step` seconds apart; step 0 = imported from a stick (all carry the same time)."""
    t = datetime.fromisoformat(start)
    plays = []
    for i in range(n):
        if gap_at == i:
            t += timedelta(seconds=gap)
        plays.append({"pos": i + 1, "at": t.isoformat(), "artist": artist, "title": f"{hid} song {i}", "seconds": 200,
                      "path": "", "added": added + "T10:00:00"})
        t += timedelta(seconds=step)
    return {"id": hid, "source": "rekordbox", "name": name or hid, "created": start, "plays": plays}


def event(uid, start, end, title=None, allday=False):
    return {"uid": uid, "calendar": "DJ", "title": title or uid, "start": start, "end": end, "location": "", "allday": allday}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "gigs.sqlite"
        self.con = gigs.connect(self.path)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def load(self, histories=(), events=()):
        gigs.store_events(self.con, list(events), ["DJ"])
        gigs.store_histories(self.con, list(histories))
        gigs.autolink(self.con)

    def view(self):
        return gigs.overview(self.con)


class SessionsTest(Base):
    def test_crash_parts_become_one_gig_and_two_sessions_a_day_stay_apart(self):
        self.load([history("noon", "2026-06-06T14:00:00", 25),
                   history("a", "2026-06-06T19:00:00", 15), history("b", "2026-06-06T20:20:00", 8)],
                  [event("lunch", "2026-06-06T14:00:00", "2026-06-06T16:00:00"),
                   event("wedding", "2026-06-06T19:00:00", "2026-06-07T00:00:00")])
        got = {g["title"]: (g["n"], len(g["parts"])) for g in self.view()["gigs"]}
        self.assertEqual(got, {"lunch": (25, 1), "wedding": (23, 2)})

    def test_under_20_tracks_is_not_a_gig_until_the_parts_add_up(self):
        ev = [event("e", "2026-06-06T19:00:00", "2026-06-07T00:00:00")]
        self.load([history("a", "2026-06-06T19:00:00", 12)], ev)
        self.assertEqual(self.view()["gigs"], [])
        self.assertEqual(self.view()["pending"], [])
        self.assertEqual(len(self.view()["small"]), 1)
        self.load([history("b", "2026-06-06T20:00:00", 12)], ev)
        self.assertEqual(self.view()["gigs"][0]["n"], 24)

    def test_a_history_left_open_over_two_days_is_split(self):
        self.load([history("h", "2026-10-18T19:00:00", 50, gap_at=25, gap=24 * 3600)],
                  [event("d1", "2026-10-18T19:00:00", "2026-10-18T23:00:00"),
                   event("d2", "2026-10-19T19:00:00", "2026-10-19T23:59:00")])
        self.assertEqual(sorted((g["title"], g["n"]) for g in self.view()["gigs"]), [("d1", 25), ("d2", 25)])

    def test_live_session_without_event_waits(self):
        self.load([history("home", "2026-03-03T10:00:00", 30)], [event("e", "2026-03-04T20:00:00", "2026-03-04T23:00:00")])
        v = self.view()
        self.assertEqual(v["gigs"], [])
        self.assertEqual([c["uid"] for c in v["pending"][0]["candidates"]], ["e"])

    def test_imported_history_is_suggested_not_linked(self):
        self.load([history("usb", "2026-10-31T18:00:00", 30, step=0, added="2026-09-01")],
                  [event("old", "2026-08-01T20:00:00", "2026-08-01T23:00:00"),
                   event("near", "2026-09-26T20:00:00", "2026-09-27T01:00:00"),
                   event("mid", "2026-09-10T20:00:00", "2026-09-10T23:00:00"),
                   event("later", "2026-11-20T20:00:00", "2026-11-20T23:00:00")])
        v = self.view()
        self.assertEqual(v["gigs"], [])
        block = v["pending"][0]
        self.assertEqual(block["kind"], "usb")
        self.assertEqual([c["uid"] for c in block["candidates"]], ["near", "mid"])

    def test_remove_stays_removed_and_can_be_undone(self):
        ev = [event("e", "2026-06-06T19:00:00", "2026-06-07T00:00:00")]
        hs = [history("a", "2026-06-06T19:00:00", 30), history("b", "2026-06-06T21:10:00", 10)]
        self.load(hs, ev)
        self.assertEqual(self.view()["gigs"][0]["n"], 40)
        gigs.set_state(self.con, ["b:1"], "unlinked")
        self.load(hs, ev)
        v = self.view()
        self.assertEqual(v["gigs"][0]["n"], 30)
        self.assertEqual(v["pending"][0]["segs"], ["b:1"])
        gigs.set_state(self.con, ["b:1"], "open")
        gigs.autolink(self.con)
        self.assertEqual(self.view()["gigs"][0]["n"], 40)

    def test_split_and_join(self):
        self.load([history("a", "2026-06-06T19:00:00", 30)], [event("e", "2026-06-06T19:00:00", "2026-06-07T00:00:00")])
        gigs.split(self.con, "a", 11)
        self.assertEqual([p["n"] for p in self.view()["gigs"][0]["parts"]], [10, 20])
        gigs.split(self.con, "a", 11, on=False)
        self.assertEqual([p["n"] for p in self.view()["gigs"][0]["parts"]], [30])

    def test_decisions_survive_a_new_read(self):
        hs = [history("usb", "2026-10-31T18:00:00", 30, step=0)]
        ev = [event("e", "2026-09-26T20:00:00", "2026-09-27T01:00:00")]
        self.load(hs, ev)
        gigs.assign(self.con, ["usb:1"], "e")
        self.load(hs, ev)
        self.load([], [])   # history and event gone at the source: the gig stays
        self.assertEqual(self.view()["gigs"][0]["title"], "e")

    def test_own_gig_needs_name_and_date(self):
        self.load([history("usb", "2026-10-31T18:00:00", 30, step=0)])
        with self.assertRaises(ValueError):
            gigs.assign(self.con, ["usb:1"], title="x", date="soon")
        gigs.assign(self.con, ["usb:1"], title="Club night", date="2026-09-01")
        self.assertEqual(self.view()["gigs"][0]["date"], "2026-09-01")

    def test_pasted_tracklist(self):
        gigs.store_events(self.con, [event("e", "2026-06-06T19:00:00", "2026-06-07T00:00:00")], ["DJ"])
        r = gigs.add_tracklist(self.con, "1. Daft Punk - One More Time\n[00:05] Stardust – Music Sounds Better\nnonsense\n", event="e")
        self.assertEqual(r["count"], 2)
        g = self.view()["gigs"][0]
        self.assertEqual((g["title"], g["n"]), ("e", 2))
        gigs.delete_tracklist(self.con, g["parts"][0]["history_id"])
        self.assertEqual(self.view()["gigs"], [])


class MatchTest(Base):
    def setUp(self):
        super().setUp()
        gigs.store_library(self.con, [
            {"id": "1", "name": "One More Time", "artist": "Daft Punk", "seconds": 320},
            {"id": "2", "name": "Gasolina", "artist": "Daddy Yankee", "seconds": 192},
            {"id": "3", "name": "Blue (Flume Remix)", "artist": "Eiffel 65", "seconds": 220}])
        gigs.add_tracklist(self.con, "Daft Punk - One More Time\nDaddy Yankee - Gasolina (Original Mix)\n"
                                     "Eiffel 65 - Blue\nNobody - Nothing At All", title="t", date="2026-01-01")

    def status(self):
        return {t["title"]: t["status"] for p in gigs.tracklist(self.con, [self.view()["gigs"][0]["parts"][0]["id"]])
                for t in p["tracks"]}

    def test_statuses_and_suggestions(self):
        s = self.status()
        self.assertEqual(s["One More Time"], "exact")
        self.assertIn(s["Gasolina (Original Mix)"], ("exact", "close"))
        self.assertEqual(s["Blue"], "missing")   # only a remix is there
        self.assertEqual(s["Nothing At All"], "missing")
        missing = {m["title"]: [x["id"] for x in m["suggestions"]] for m in self.view()["missing"]}
        self.assertEqual(missing["Blue"], ["3"])
        self.assertEqual(missing["Nothing At All"], [])

    def test_file_tags_are_ignored_but_versions_are_not(self):
        self.assertEqual(gigs.track_key("", "Daft Punk - One More Time [320kb]"), gigs.track_key("Daft Punk", "One More Time"))
        self.assertNotEqual(gigs.track_key("Eiffel 65", "Blue (Flume Remix)"), gigs.track_key("Eiffel 65", "Blue"))

    def test_your_picks_are_kept(self):
        blue = gigs.track_key("Eiffel 65", "Blue")
        gigs.set_match(self.con, blue, "3")
        gigs.match_tracks(self.con)
        self.assertEqual(self.status()["Blue"], "user")
        gigs.set_match(self.con, blue, how="absent")
        gigs.match_tracks(self.con)
        self.assertEqual(self.status()["Blue"], "absent")
        gigs.set_match(self.con, blue, how="reset")
        self.assertEqual(self.status()["Blue"], "missing")
        with self.assertRaises(ValueError):
            gigs.set_match(self.con, blue, "99")

    def test_library_search_takes_wildcards_literally(self):
        self.assertEqual([t["id"] for t in gigs.search_library(self.con, "punk one")], ["1"])
        self.assertEqual(gigs.search_library(self.con, "%"), [])


class PlayedTest(Base):
    def setUp(self):
        super().setUp()
        gigs.store_library(self.con, [{"id": "1", "name": "One More Time", "artist": "Daft Punk", "seconds": 320},
                                      {"id": "2", "name": "Gasolina", "artist": "Daddy Yankee", "seconds": 192}])
        self.a = gigs.add_tracklist(self.con, "Daddy Yankee - Gasolina\nDaft Punk - One More Time", title="Hochzeit A", date="2026-01-01")["gig"]
        self.b = gigs.add_tracklist(self.con, "Daft Punk - One More Time (Original Mix)\nNobody - Gone", title="Club B", date="2026-02-01")["gig"]

    def test_counts_gigs_and_filters(self):
        r = gigs.played(self.con)
        self.assertEqual([(t["title"], len(t["gigs"])) for t in r["tracks"]][0], ("One More Time", 2))
        self.assertEqual({t["title"] for t in gigs.played(self.con, gig="hochzeit")["tracks"]}, {"Gasolina", "One More Time"})
        self.assertEqual([t["title"] for t in gigs.played(self.con, q="punk")["tracks"]], ["One More Time"])

    def test_playlist_plan(self):
        one = gigs.playlist_plan(self.con, [self.a])
        self.assertEqual([t["id"] for t in one["tracks"]], ["2", "1"])
        both = gigs.playlist_plan(self.con, [self.a, self.b])
        self.assertEqual([t["id"] for t in both["tracks"]], ["1", "2"])
        self.assertEqual(both["left_out"], ["Nobody - Gone"])
        self.assertEqual([t["id"] for t in gigs.playlist_plan(self.con, [self.a, self.b], 2)["tracks"]], ["1"])


class PlaylistWriteTest(unittest.TestCase):
    def test_only_new_playlists_and_only_ours_are_removed(self):
        import gigs_web
        removed = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"DJ_TOOLS_GIGS_DB": str(Path(d) / "g.sqlite")}), \
                mock.patch.object(gigs_web.music_app, "create_playlist",
                                  lambda name, ids: {"status": "exists"} if name == "old" else {"status": "made", "id": "P1", "added": len(ids)}), \
                mock.patch.object(gigs_web.music_app, "delete_playlist", removed.append):
            self.assertEqual(gigs_web._make_playlist("old", ["1"])[0], 409)
            self.assertEqual(gigs_web._make_playlist("new", ["1"]), (200, {"id": "P1", "added": 1}))
            self.assertEqual(gigs_web._delete_playlist("someone-elses")[0], 400)
            self.assertEqual(gigs_web._delete_playlist("P1")[0], 200)
        self.assertEqual(removed, ["P1"])


class SourcesTest(Base):
    def test_traktor_file(self):
        import gig_sources
        nml = """<NML><COLLECTION>
<ENTRY TITLE="Song" ARTIST="Act"><LOCATION DIR="/:Music/:" FILE="a.mp3" VOLUME="HD"/><INFO PLAYTIME="200" IMPORT_DATE="2020/6/2"/></ENTRY>
</COLLECTION><PLAYLISTS><NODE><SUBNODES><NODE><PLAYLIST>
<ENTRY><PRIMARYKEY KEY="HD/:Music/:a.mp3"/><EXTENDEDDATA PLAYEDPUBLIC="0" STARTDATE="132384284" STARTTIME="100"/></ENTRY>
<ENTRY><PRIMARYKEY KEY="HD/:Music/:a.mp3"/><EXTENDEDDATA PLAYEDPUBLIC="1" STARTDATE="132384284" STARTTIME="72000"/></ENTRY>
</PLAYLIST></NODE></SUBNODES></NODE></PLAYLISTS></NML>"""
        (Path(self.tmp.name) / "history_x.nml").write_text(nml)
        h, = gig_sources.traktor_histories([Path(self.tmp.name)])
        self.assertEqual(h["plays"], [{"artist": "Act", "title": "Song", "seconds": 200, "path": "/Music/a.mp3",
                                       "added": "2020-06-02", "pos": 1, "at": "2020-06-28T20:00:00"}])

    def test_traktor_needs_more_than_20_tracks(self):
        for hid, n, day in (("t20", 20, "2021-05-05"), ("t21", 21, "2021-06-06")):
            h = history(hid, day + "T20:00:00", n)
            h["source"] = "traktor"
            gigs.store_histories(self.con, [h])
        v = self.view()
        self.assertEqual([b["n"] for b in v["pending"]], [21])
        self.assertEqual(v["small"], [])

    def test_text_export_with_a_header_row(self):
        text = "#\tArtwork\tTrack Title\tArtist\n1\t\tOne More Time\tDaft Punk\n"
        self.assertEqual(gigs.parse_tracklist(text), [{"artist": "Daft Punk", "title": "One More Time"}])


class BackupTest(Base):
    def test_keeps_the_newest_copies(self):
        for _ in range(gigs.KEEP_BACKUPS + 3):
            gigs.backup(self.con, self.path)
        self.assertEqual(len(list((self.path.parent / "gig_backups").glob("*.sqlite"))), gigs.KEEP_BACKUPS)


class SyncTest(unittest.TestCase):
    def test_a_full_update_with_a_streaming_track(self):
        import gig_sources
        import gigs_web
        h = history("a", "2026-06-06T19:00:00", 25)
        h["plays"][0].update(title="$A7:x", artist="$A7:y", path="spotify:track:abc")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"DJ_TOOLS_SETTINGS": str(Path(d) / "s.json"), "DJ_TOOLS_GIGS_DB": str(Path(d) / "g.sqlite")}), \
                mock.patch.object(gig_sources, "rekordbox_histories", lambda p: [h]), \
                mock.patch.object(gig_sources, "calendar_events", lambda n: [event("e", "2026-06-06T19:00:00", "2026-06-07T00:00:00")]), \
                mock.patch.object(gig_sources, "resolve_streaming", lambda hs, known: {"spotify:track:abc": ("Real", "Name")}), \
                mock.patch.object(gigs_web.music_app, "library_signatures", lambda: [{"id": "1", "name": "Name", "artist": "Real", "seconds": 200}]):
            gigs_web.run_sync()
            self.assertEqual(gigs_web.SYNC["problems"], [])
            con = gigs.connect()
            try:
                self.assertEqual(gigs.overview(con)["counts"]["exact"], 1)
            finally:
                con.close()


class CalendarChoiceTest(unittest.TestCase):
    def test_default_is_the_dj_calendar(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("DJ_TOOLS_SETTINGS")
            os.environ["DJ_TOOLS_SETTINGS"] = str(Path(d) / "s.json")
            try:
                import gigs_web
                self.assertEqual(gigs_web.chosen_calendars(), ["DJ"])
            finally:
                if old is None:
                    del os.environ["DJ_TOOLS_SETTINGS"]
                else:
                    os.environ["DJ_TOOLS_SETTINGS"] = old


if __name__ == "__main__":
    unittest.main()
