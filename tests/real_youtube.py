#!/usr/bin/env python3
"""Fetches two freely licensed songs (Kevin MacLeod, CC BY) from the real YouTube and one from SoundCloud.

    YTDLP=/path/yt-dlp QJS=/path/qjs python3 tests/real_youtube.py
"""
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())

import importer  # noqa: E402
import youtube  # noqa: E402
from common import Unavailable  # noqa: E402

SONGS = [("YouTube", "Carefree", 205), ("YouTube", "Sneaky Snitch", 136), ("SoundCloud", "Monkeys Spinning Monkeys", 125)]


def fetch(source, title, duration):
    track = {"title": title, "short": title, "artist": "Kevin MacLeod", "artists": ["Kevin MacLeod"], "album": "", "duration": duration}
    begin = time.monotonic()
    urls = youtube.search(track, source)
    found = time.monotonic() - begin
    assert urls, f"{title}: nothing found"
    with tempfile.TemporaryDirectory() as folder:
        path = youtube.download(urls[0], folder, source)
        importer.verify(path, track)
        return f"{source}: {title} -> {os.path.basename(path)}, {os.path.getsize(path) / 1e6:.1f} MB, " \
               f"found after {found:.1f}s, complete after {time.monotonic() - begin:.1f}s, {urls[0]}"


def attempt(song):
    try:
        return True, "ok      " + fetch(*song)
    except Unavailable as exc:  # nothing that Songwell could change; it uses SoundCloud then
        return youtube.refused(), f"refused {song[0]}: {song[1]}: {exc}"
    except Exception as exc:  # pylint: disable=broad-except
        return False, f"FAILED  {song[0]}: {song[1]}: {exc!r}"


with ThreadPoolExecutor(3) as pool:
    results = list(pool.map(attempt, SONGS))
print("\n".join(text for _, text in results))
sys.exit(not all(good for good, _ in results))
