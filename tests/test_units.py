#!/usr/bin/env python3
"""Fast tests without network: choosing files, names, tags and answers."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
STATE = tempfile.mkdtemp()
os.environ.update(STATE_DIR=STATE, SLSKD_CONFIG=os.path.join(STATE, "slskd.yml"), SLSKD_API_KEY="k" * 20)

import formats  # noqa: E402
import importer  # noqa: E402
import matching  # noqa: E402
import soulseek  # noqa: E402
import streaming  # noqa: E402
from common import Rejected, Settings, fold  # noqa: E402


def track(title="Around the World", artist="Daft Punk", album="Homework", duration=429, **more):
    return {"id": "1", "title": title, "short": more.pop("short", title), "artist": artist, "artists": [artist], "album": album,
            "album_id": "2", "artist_id": "3", "duration": duration, "track": 7, "disc": 1, "date": "1997-01-20",
            "isrc": "", "explicit": False, **more}


def file(name, length=429, size=48_000_000, **more):
    return {"filename": name, "size": size, "length": length, **more}


FREE = {"username": "a", "hasFreeUploadSlot": True, "queueLength": 0, "uploadSpeed": 2_000_000}


def points(wanted, item, quality="lossless", response=None):
    return matching.score(wanted, item, response or FREE, quality)


class Matching(unittest.TestCase):
    def test_right_song(self):
        self.assertIsNotNone(points(track(), file(r"@@x\Music\Daft Punk\Homework\07 - Around the World.flac")))
        self.assertIsNotNone(points(track(), file(r"x\Daft Punk - Around_the_World.mp3", size=17_000_000, bitRate=320)))

    def test_other_recordings(self):
        for name in ("Around the World (Live)", "Around the World [Remix]", "Around the World (Karaoke Version)",
                     "Around the World nightcore", "Harder Better Faster"):
            self.assertIsNone(points(track(), file(rf"x\Daft Punk\{name}.flac")), name)
        self.assertIsNone(points(track(), file(r"x\Red Hot Chili Peppers\Around the World.flac")))

    def test_wanted_version(self):
        live = track("Around the World (Live)", short="Around the World")
        self.assertIsNotNone(points(live, file(r"x\Daft Punk\Around the World (Live).flac")))
        self.assertIsNone(points(live, file(r"x\Daft Punk\Around the World.flac")))
        remaster = track("Heroes (2017 Remaster)", "David Bowie", "Heroes", 370, short="Heroes")
        self.assertIsNotNone(points(remaster, file(r"x\David Bowie\Heroes\03 Heroes.flac", 371)))

    def test_length_and_size(self):
        self.assertIsNone(points(track(), file(r"x\Daft Punk\Around the World.flac", 241)))
        self.assertIsNone(points(track(), file(r"x\Daft Punk\Around the World.flac", size=5_000_000)))
        self.assertIsNone(points(track(), file(r"x\Daft Punk\Around the World.exe")))
        self.assertIsNone(points(track(), file(r"x\Daft Punk\Around the World.flac", isLocked=True)))

    def test_features_and_signs(self):
        song = track("Get Lucky (feat. Pharrell Williams)", album="RAM", duration=369)
        self.assertIsNotNone(points(song, file(r"x\Daft Punk\08 Get Lucky.flac", 369)))
        self.assertIsNotNone(points(track("Déjà Vu", "Beyoncé", "B'Day", 240), file("x/Beyonce/BDay/Deja Vu.flac", 240)))
        self.assertIsNotNone(points(track("夜に駆ける", "YOASOBI", "THE BOOK", 261), file("x/YOASOBI/01 夜に駆ける.flac", 261)))
        self.assertIsNotNone(points(track("???", "Someone", "", 200), file("x/Someone/???.flac", 200)))

    def test_quality(self):
        flac = file(r"x\Daft Punk\Homework\Around the World.flac")
        mp3 = file(r"x\Daft Punk\Homework\Around the World.mp3", size=17_000_000, bitRate=320)
        low = file(r"x\Daft Punk\Homework\Around the World.mp3", size=6_900_000, bitRate=128)
        self.assertGreater(points(track(), flac), points(track(), mp3))
        self.assertGreater(points(track(), mp3, "high"), points(track(), flac, "high"))
        self.assertGreater(points(track(), mp3), points(track(), low))

    def test_rank(self):
        name = r"x\Daft Punk\Homework\Around the World.flac"
        busy = {"username": "busy", "queueLength": 40, "files": [file(name)]}
        free = {**FREE, "username": "free", "files": [file(name), file(name.replace("Homework", "Mix"))]}
        ranked = matching.rank(track(), [busy, free])
        self.assertEqual([item["username"] for item in ranked], ["free", "busy"])
        self.assertIn("Homework", ranked[0]["filename"])

    def test_queries(self):
        found = matching.queries(track("Get Lucky (Radio Edit - feat. Pharrell)", short="Get Lucky", album="RAM"))
        self.assertTrue(all("pharrell" not in text and len(text) > 2 for text in found), found)
        self.assertIn("*aft punk get lucky", found)
        self.assertEqual(matching.queries(track("Déjà Vu", "Simon & Garfunkel", ""))[:2], ["simon garfunkel déjà vu", "simon garfunkel deja vu"])
        self.assertEqual(matching.queries(track("Don't Stop", "And", ""))[0], "and don t stop")


class SearchOrder(unittest.TestCase):
    @staticmethod
    def order(query, *songs):
        return sorted(songs, key=lambda song: -matching.relevance(query, song[0], song[1], "", song[2]))

    def test_well_known_first(self):
        known = ("Moonlight on the River", "Mac DeMarco", 0.71)
        others = [("Moonlight On The River", "Jimmy Dorsey", 0.02), ("Moonlight on the River (Ending, Slowed)", "diorelic", 0.95),
                  ("Joy", "Katie Melua", 0.99), ("Moonlight On River", "Somebody", 0.1)]
        for query in ("moonlight on the river", "moonlight on river", "Moonlight in the river", "moonlight riv", "moonligt river",
                      "mac de marco moonlight"):
            self.assertEqual(self.order(query, *others, known)[0], known, query)

    def test_asked_version(self):
        plain, live = ("Creep", "Radiohead", 0.9), ("Creep (Live)", "Radiohead", 0.4)
        self.assertEqual(self.order("creep", live, plain)[0], plain)
        self.assertEqual(self.order("creep live", plain, live)[0], live)
        remaster = ("Yesterday (Remastered 2015)", "The Beatles", 0.8)
        self.assertEqual(self.order("yesterday", ("Yesterday", "Nobody", 0.7), remaster)[0], remaster)

    def test_words(self):
        self.assertEqual(matching.without_small_words("Moonlight on River"), "moonlight river")
        self.assertEqual(matching.without_small_words("Hello World"), "")
        self.assertTrue(matching.related("beyonse", "Beyoncé"))
        self.assertFalse(matching.related("moonlight on the river", "Falling In Reverse"))
        for odd in ("???", "", "a"):
            matching.relevance(odd, "???", "", "", 0.5)


class Recordings(unittest.TestCase):
    """Pages of YouTube and SoundCloud."""

    @staticmethod
    def points(wanted, title, channel, duration):
        return matching.score_recording(wanted, {"title": title, "channel": channel, "duration": duration})

    def test_right_song(self):
        song = track("One More Time", duration=320)
        audio = self.points(song, "Daft Punk - One More Time (Official Audio)", "Daft Punk", 321)
        video = self.points(song, "Daft Punk - One More Time (Official Video)", "Daft Punk", 322)
        copy = self.points(song, "Daft Punk - One More Time (Lyrics)", "Somebody", 321)
        self.assertTrue(audio > video > copy > 0)
        self.assertIsNotNone(self.points(song, "One More Time", "Daft Punk - Topic", 320))
        self.assertIsNotNone(self.points(track("Sonne", "Rammstein", "", 272), "Sonne", "RammsteinVEVO", 273))

    def test_other_recordings(self):
        song = track("One More Time", duration=320)
        for title, channel, duration in (
                ("Daft Punk - One More Time (Live)", "Daft Punk", 320), ("Daft Punk - One More Time slowed", "x", 320),
                ("Daft Punk - One More Time", "Daft Punk", 330), ("Daft Punk - One More Time REACTION", "x", 320),
                ("One More Time", "Somebody", 320), ("Daft Punk - Aerodynamic", "Daft Punk", 320),
                ("Daft Punk - One More Time", "Daft Punk", None)):
            self.assertIsNone(self.points(song, title, channel, duration), (title, channel, duration))


class Files(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(importer.target_path({**track("AC/DC: ..", "../x"), "album_artist": "..", "disc": 2}, "flac"),
                         "Unknown/Homework (1997)/2-07 AC_DC_.flac")
        name = importer.safe_name("ü" * 300)
        self.assertLessEqual(len(name.encode()), 120)
        self.assertEqual(importer.safe_name("a\x00b\nc"), "a_b_c")

    def test_fold(self):
        self.assertEqual(fold("Beyoncé & JAY-Z — Déjà_Vu!"), "beyonce and jay z deja vu")


class Formats(unittest.TestCase):
    def test_xml(self):
        raw = (b'<?xml version="1.0" encoding="UTF-8"?>\n<subsonic-response xmlns="http://subsonic.org/restapi" status="ok" version="1">'
               b'<searchResult3></searchResult3></subsonic-response>')
        answer = formats.Answer(raw, "xml")
        answer.extend("searchResult3", "song", [formats.song(track('<"&>'), "mp3")])
        again = formats.Answer(answer.data(), "xml")
        self.assertEqual(again.items("searchResult3", "song")[0]["title"], '<"&>')

    def test_jsonp(self):
        answer = formats.Answer(b'cb({"subsonic-response":{"status":"ok","searchResult3":{}}})', "jsonp")
        answer.extend("searchResult3", "song", [formats.song(track(), "mp3")])
        self.assertTrue(answer.data().startswith(b"cb({") and answer.data().endswith(b"})"))

    def test_range(self):
        self.assertEqual(streaming.byte_range("bytes=0-", 100), (0, 99))
        self.assertEqual(streaming.byte_range("bytes=10-500", 100), (10, 99))
        self.assertEqual(streaming.byte_range("bytes=-10", 100), (90, 99))
        self.assertIsNone(streaming.byte_range("bytes=0-1,5-6", 100))


class Configuration(unittest.TestCase):
    def test_settings(self):
        path = os.path.join(STATE, "settings.json")
        settings = Settings(path)
        settings.update({"quality": "high", "min_free_gb": 5})
        self.assertEqual(Settings(path)["quality"], "high")
        self.assertEqual(Settings(path).expected, "mp3")
        settings.update({"source": "instant"})
        self.assertEqual(Settings(path).expected, "m4a")
        for bad in ({"quality": "best"}, {"source": "tape"}, {"who": 1}, {"min_free_gb": True}, {"other": 1}):
            self.assertRaises(Rejected, settings.update, bad)

    def test_soulseek(self):
        soulseek.write_config("me", 'p"a: #\\ß', True)
        self.assertEqual(soulseek.read_login(), {"username": "me", "password": 'p"a: #\\ß', "share": True})
        self.assertEqual(os.stat(os.environ["SLSKD_CONFIG"]).st_mode & 0o777, 0o640)
        self.assertRaises(Rejected, soulseek.write_config, "a\nb", "x", False)
        self.assertRaises(Rejected, soulseek.write_config, "me", "", False)


if __name__ == "__main__":
    unittest.main()
