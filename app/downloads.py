"""The download queue: finds a song on Soulseek, fetches it, adds it to Navidrome and remembers where it went."""
from __future__ import annotations

import itertools
import logging
import os
import queue
import shutil
import sqlite3
import threading
import time

import catalog
import importer
import matching
import soulseek
from common import INCOMING_DIR, MUSIC_DIR, Cache, Rejected, Settings, Unavailable
from navidrome import Library

log = logging.getLogger("songwell")
WORKERS = 4
NOW, SOON, LATER = 0, 1, 2  # somebody is listening, a single song, part of an album


class Store:
    """Which catalog song is which song in Navidrome. Survives restarts."""

    def __init__(self, path: str):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS songs (
                id TEXT PRIMARY KEY, album_id TEXT, title TEXT, artist TEXT, album TEXT,
                state TEXT, error TEXT DEFAULT '', path TEXT DEFAULT '',
                song TEXT DEFAULT '', song_album TEXT DEFAULT '', changed INTEGER)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS songs_song ON songs (song)")
            self.db.execute("CREATE INDEX IF NOT EXISTS songs_song_album ON songs (song_album)")

    def all(self, sql: str, *values) -> list:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, values).fetchall()]

    def one(self, sql: str, *values):
        return next(iter(self.all(sql, *values)), None)

    def run(self, sql: str, *values):
        with self.lock, self.db:
            self.db.execute(sql, values)

    def get(self, track_id: str):
        return self.one("SELECT * FROM songs WHERE id = ?", track_id)

    def queued(self, track: dict):
        self.run("""INSERT INTO songs (id, album_id, title, artist, album, state, changed) VALUES (?, ?, ?, ?, ?, 'queued', ?)
                    ON CONFLICT (id) DO UPDATE SET state = 'queued', error = '', changed = excluded.changed""",
                 track["id"], track["album_id"], track["title"], track["artist"], track["album"], int(time.time()))

    def set(self, track_id: str, **values):
        values["changed"] = int(time.time())
        columns = ", ".join(f"{name} = ?" for name in values)
        self.run(f"UPDATE songs SET {columns} WHERE id = ?", *values.values(), track_id)


class Job:
    """One song on its way into the library. Streams wait on `changed` and may read the growing file."""

    def __init__(self, track: dict, priority: int):
        self.track, self.priority = track, priority
        self.id = track["id"]
        self.changed = threading.Condition()
        self.started = False
        self.cancelled = False
        self.state = "queued"  # queued, searching, waiting, downloading, importing, done, failed
        self.error = ""
        self.size = self.bytes = 0
        self.username = ""
        self.source = None  # (path, size, kind) as soon as there is something to play

    def update(self, **values):
        with self.changed:
            for name, value in values.items():
                setattr(self, name, value)
            self.changed.notify_all()

    @property
    def over(self) -> bool:
        return self.state in ("done", "failed")

    def view(self) -> dict:
        return {"id": self.id, "title": self.track["title"], "artist": self.track["artist"], "album": self.track["album"],
                "album_id": self.track["album_id"], "state": self.state, "error": self.error, "size": self.size,
                "bytes": self.bytes, "from": self.username}


class Downloads:
    def __init__(self, store: Store, settings: Settings, library: Library):
        self.store, self.settings, self.library = store, settings, library
        self.lock = threading.Lock()
        self.jobs: dict = {}
        self.queue: queue.PriorityQueue = queue.PriorityQueue()
        self.order = itertools.count()
        self.album_results = Cache(900, 50)
        self.album_locks = Cache(3600, 200)

    def start(self):
        for number in range(WORKERS):
            # One worker is reserved for songs that somebody wants to hear right now.
            threading.Thread(target=self._work, args=(number == 0,), daemon=True, name=f"download-{number}").start()
        threading.Thread(target=self._resume, daemon=True).start()

    def _resume(self):
        """Continue what was interrupted by a restart."""
        for row in self.store.all("SELECT id FROM songs WHERE state = 'queued' ORDER BY changed"):
            for _ in range(5):
                try:
                    self.add(catalog.track(row["id"]), LATER)
                    break
                except Rejected as exc:
                    self.store.set(row["id"], state="failed", error=str(exc))
                    break
                except Unavailable:
                    time.sleep(30)

    # --- Requests ---

    def located(self, track_id: str):
        """The Navidrome id of a catalog song that is in the library, or None."""
        row = self.store.get(track_id)
        if not row or row["state"] != "done":
            return None
        if row["song"]:
            if not os.path.exists(os.path.join(MUSIC_DIR, row["path"])):
                song = self.library.get(row["song"])
                if not song:
                    self.store.run("DELETE FROM songs WHERE id = ?", track_id)  # deleted, so it can be fetched again
                    return None
                self.store.set(track_id, path=song["path"], song_album=song["albumId"])  # moved or renamed
            return row["song"]
        # The file was imported, but Navidrome had not listed it in time.
        song = self.library.find(row["path"])
        if song:
            self.store.set(track_id, song=song["id"], song_album=song["albumId"])
            return song["id"]
        return None

    def add(self, track: dict, priority: int = SOON) -> Job:
        with self.lock:
            job = self.jobs.get(track["id"])
            if job and not job.over:
                if priority < job.priority and not job.started:
                    job.priority = priority
                    self.queue.put((priority, next(self.order), job))
                return job
            free = shutil.disk_usage(MUSIC_DIR).free / 1e9
            if free < self.settings["min_free_gb"]:
                raise Rejected(f"only {free:.1f} GB are free, so nothing is downloaded")
            job = self.jobs[track["id"]] = Job(track, priority)
            self.store.queued(track)
            for old in [key for key, value in self.jobs.items() if value.over][:-100]:
                del self.jobs[old]
            self.queue.put((priority, next(self.order), job))
            return job

    def cancel(self, track_id: str):
        with self.lock:
            job = self.jobs.get(track_id)
        if job and not job.over:
            job.cancelled = True
            if not job.started:
                self._finish(job, "failed", "cancelled")

    def _finish(self, job: Job, state: str, error: str = "", **values):
        self.store.set(job.id, state=state, error=error, **values)
        job.update(state=state, error=error)

    # --- Work ---

    def _work(self, reserved: bool):
        while True:
            entry = self.queue.get()
            if reserved and entry[0] != NOW:
                self.queue.put(entry)
                time.sleep(0.2)
                continue
            job = entry[2]
            with self.lock:
                if job.started or job.over:
                    continue  # it was queued a second time with a higher priority
                job.started = True
            try:
                self._run(job)
            except (Rejected, Unavailable) as exc:
                log.warning("%s – %s: %s", job.track["artist"], job.track["title"], exc)
                self._finish(job, "failed", str(exc))
            except Exception:  # a worker must survive everything
                log.exception("unexpected error with %s", job.id)
                self._finish(job, "failed", "unexpected error, see the log")

    def _candidates(self, job: Job):
        """Yield files to try, best first, and search again with other words when they run out."""
        track, quality, seen = job.track, self.settings["quality"], set()

        def fresh(responses):
            for candidate in matching.rank(track, responses, quality)[:4]:
                key = (candidate["username"], candidate["filename"])
                if key not in seen:
                    seen.add(key)
                    yield candidate

        if job.priority == LATER and track["album_id"]:
            yield from fresh(self._album_search(job))
        for text in matching.queries(track):
            if job.cancelled:
                return
            job.update(state="searching")
            yield from fresh(soulseek.search(text, urgent=job.priority == NOW))

    def _album_search(self, job: Job) -> list:
        """One search for the whole album saves a search for each of its songs."""
        key = job.track["album_id"]
        with self.lock:
            lock = self.album_locks.get(key) or self.album_locks.put(key, threading.Lock())
        with lock:
            found = self.album_results.get(key)
            if found is None:
                job.update(state="searching")
                artist = matching.search_words(job.track.get("album_artist") or job.track["artist"])
                found = soulseek.search(f"{artist} {matching.search_words(matching.plain_title(job.track['album']))}")
                self.album_results.put(key, found)
            return found

    def _run(self, job: Job):
        tried, reason = 0, "nobody shares this song right now"
        for candidate in self._candidates(job):
            if job.cancelled:
                break
            if tried >= 6:
                break
            tried += 1
            folder = f"{job.id}-{tried}"
            try:
                path = self._fetch(job, candidate, folder)
                if path:
                    importer.verify(path, job.track)
                    self._import(job, path)
                    return
                reason = "no download went through, please try again later"
            except Rejected as exc:
                log.info("%s from %s: %s", job.track["title"], candidate["username"], exc)
                reason = str(exc)
                job.update(source=None)
            finally:
                importer.remove_download(folder, INCOMING_DIR)
        raise Rejected("cancelled" if job.cancelled else reason)

    def _fetch(self, job: Job, candidate: dict, folder: str):
        """Download one file. Returns None if the other side is too slow, so that the next one gets a chance."""
        download = soulseek.Download(candidate, folder)
        job.update(state="waiting", username=candidate["username"], size=candidate["size"], bytes=0, source=None)
        try:
            download.start()
        except Unavailable as exc:  # usually: the user went offline
            raise Rejected(str(exc)) from exc
        kind = matching.extension(candidate["filename"])
        patience = 10 if job.priority == NOW else 90
        last_bytes, last_change = 0, time.monotonic()
        try:
            while not download.finished:
                if job.cancelled:
                    return None
                download.refresh()
                now = time.monotonic()
                if download.bytes > last_bytes:
                    last_bytes, last_change = download.bytes, now
                    if job.source is None:
                        partial = download.partial_file()
                        if partial:
                            job.update(source=(partial, download.size, kind))
                    job.update(state="downloading", bytes=download.bytes)
                elif now - last_change > (patience if not last_bytes else 20):
                    log.info("%s from %s: no progress", job.track["title"], download.username)
                    return None
                time.sleep(0.4)
            if not download.succeeded:
                raise Rejected(download.error or download.state)
            path = download.finished_file()
            if not path:
                raise Rejected("the finished file is missing")
            job.update(source=(path, download.size, kind), bytes=download.size)
            return path
        finally:
            if not download.succeeded:
                job.update(source=None)
            download.cancel()

    def _import(self, job: Job, path: str):
        job.update(state="importing")
        relative = importer.add(path, job.track, self.settings["lyrics"])
        song = None
        try:
            song = self.library.wait_for(relative)
        except Unavailable as exc:
            log.warning("%s", exc)
        log.info("Added %s – %s (%s)", job.track["artist"], job.track["title"], os.path.splitext(relative)[1][1:])
        self._finish(job, "done", path=relative, song=song["id"] if song else "", song_album=song["albumId"] if song else "")
