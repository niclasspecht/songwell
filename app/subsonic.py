"""The Subsonic API as seen by client apps: Navidrome's answers plus entries from the online catalog.

Entries from the catalog have ids that start with "sw-". As soon as such a song is in the library, its id is
translated to the real one, so ids that an app has remembered keep working.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import re
import threading
import time
import urllib.parse

import catalog
import formats
import streaming
from common import NAVIDROME_URL, Cache, Rejected, Settings, Unavailable, fold
from downloads import NOW, SOON, LATER, Downloads
from formats import ALBUM, ARTIST, PREFIX, SONG
from matching import FORMATS
from navidrome import subsonic

log = logging.getLogger("songwell")
LOGIN_KEYS = ("u", "p", "t", "s", "apiKey", "v", "c", "jwt")
ID_KEYS = ("id", "albumId", "artistId", "songId", "songIdToAdd", "mediaId", "current")
HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization",
               "proxy-authenticate", "host", "content-length", "expect"}
MAX_BODY = 8 * 1024 * 1024
WAIT_SECONDS = 1800  # how long "add to playlist" and similar wishes wait for a download


class LoginFailed(Rejected):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Request:
    """One API call with its parameters from the address and, if used, from the form in the body."""

    def __init__(self, handler, body: bytes):
        parts = urllib.parse.urlsplit(handler.path)
        self.handler, self.body, self.raw_path = handler, body, handler.path
        self.endpoint = parts.path.split("/rest/", 1)[-1].removesuffix(".view")
        self.pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        self.is_form = handler.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded")
        if self.is_form:
            self.pairs += urllib.parse.parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True)
        self.form = self.get("f") or "xml"

    def get(self, key: str, default: str = "") -> str:
        return next((value for name, value in self.pairs if name == key), default)

    def all(self, key: str) -> list:
        return [value for name, value in self.pairs if name == key]

    def number(self, key: str, default: int) -> int:
        value = self.get(key)
        return int(value) if re.fullmatch(r"\d{1,9}", value) else default

    def summary(self) -> str:
        """For the log: who asks for what, without login data."""
        entry = next((value for key, value in self.pairs if key in ID_KEYS), "")
        return " ".join(re.sub(r"[^\w.-]", "_", part)[:40] for part in (self.get("c") or "app", self.endpoint, entry) if part)

    @property
    def login(self) -> list:
        return [(key, value) for key, value in self.pairs if key in LOGIN_KEYS]

    @property
    def foreign(self) -> bool:
        return any(key in ID_KEYS and value.startswith(PREFIX) for key, value in self.pairs)


class Subsonic:
    def __init__(self, downloads: Downloads, settings: Settings):
        self.downloads, self.settings = downloads, settings
        self.logins = Cache(300)
        self.artists = Cache(24 * 3600)
        self.version = ""

    # --- Entry point ---

    def handle(self, request: Request):
        try:
            if request.foreign and request.endpoint == "stream" and self._continue(request):
                return
            if request.foreign:
                self._translate(request)
            if request.foreign:
                if request.endpoint != "getCoverArt":
                    log.info("%s", request.summary())
                self._user(request)  # Navidrome never sees these requests, so check the login here
                action = getattr(self, "_do_" + request.endpoint, None)
                if action:
                    action(request)
                else:
                    raise Rejected("not available for songs outside of the library")
            elif request.endpoint in ("search2", "search3", "getAlbum", "getArtist") and self.settings["online_search"]:
                self._extended(request)
            else:
                self.forward(request)
        except LoginFailed as exc:
            log.info("%s: %s", request.summary(), exc)
            self._fail(request, exc.code, str(exc))
        except Rejected as exc:
            log.info("%s: %s", request.summary(), exc)
            self._fail(request, 70, str(exc))
        except Unavailable as exc:
            log.warning("%s: %s", request.endpoint, exc)
            self._fail(request, 0, str(exc))

    def _translate(self, request: Request):
        """Replace catalog ids of songs that are in the library by now."""
        known = {}
        for key, value in request.pairs:
            if key in ID_KEYS and value.startswith(SONG) and value not in known:
                try:
                    known[value] = self.downloads.located(value[len(SONG):])
                except Unavailable:
                    known[value] = None
        if any(known.values()):
            request.pairs = [(key, known.get(value) or value if key in ID_KEYS else value) for key, value in request.pairs]
            request.raw_path = None  # the original address is no longer right

    def _user(self, request: Request) -> dict:
        """Check the login with Navidrome and return {'name': …, 'admin': …}."""
        key = hashlib.sha256(json.dumps(sorted(request.login)).encode()).hexdigest()
        user = self.logins.get(key)
        if user is None:
            reply = subsonic("ping", request.login)
            if reply.get("status") != "ok":
                error = reply.get("error", {})
                raise LoginFailed(error.get("code", 40), error.get("message", "wrong user name or password"))
            name = request.get("u")
            if not name:  # with an API key only the server knows the user
                name = subsonic("tokenInfo", request.login).get("tokenInfo", {}).get("username", "")
            self.version = reply.get("serverVersion", "")
            details = subsonic("getUser", request.login + [("username", name)])
            user = self.logins.put(key, {"name": name,
                                         "admin": bool(details.get("user", {}).get("adminRole"))})
        return user

    def _may_download(self, request: Request) -> bool:
        return self.settings["who"] == "all" or self._user(request)["admin"]

    def _want(self, request: Request, track_id: str, priority: int):
        if not self._may_download(request):
            raise Rejected("only administrators may add music on this server")
        return self.downloads.add(catalog.track(track_id), priority)

    # --- Answers ---

    def _reply(self, request: Request, **body):
        content_type, data = formats.render(body, request.form, self._callback(request), self.version)
        request.handler.send_data(200, data, content_type)

    @staticmethod
    def _callback(request: Request) -> str:
        name = request.get("callback")
        return name if re.fullmatch(r"[\w.$]{1,100}", name) else ""

    def _fail(self, request: Request, code: int, message: str):
        if request.handler.answered:  # part of a song is already on its way
            request.handler.close_connection = True
            return
        content_type, data = formats.render({"status": "failed", "error": {"code": code, "message": message}},
                                            request.form, self._callback(request), self.version)
        request.handler.send_data(200, data, content_type)

    # --- Passing requests on to Navidrome ---

    def forward(self, request: Request):
        """Hand the request to Navidrome and the answer back, without keeping either in memory."""
        handler = request.handler
        headers = {key: value for key, value in handler.headers.items() if key.lower() not in HOP_HEADERS}
        method, path, body = handler.command, request.raw_path, request.body
        if path is None:
            if request.is_form:
                path = f"/rest/{request.endpoint}"
                body = urllib.parse.urlencode(request.pairs).encode()
            else:
                path = f"/rest/{request.endpoint}?{urllib.parse.urlencode(request.pairs)}"
        target = urllib.parse.urlsplit(NAVIDROME_URL)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=300)
        try:
            try:
                connection.request(method, path, body or None, headers)
                response = connection.getresponse()
            except OSError as exc:
                raise Unavailable(f"Navidrome: {exc}") from exc
            handler.send_response(response.status)
            length = response.getheader("Content-Length")
            for key, value in response.getheaders():
                if key.lower() not in HOP_HEADERS and key.lower() not in ("date", "server"):
                    handler.send_header(key, value)
            if length is not None or method == "HEAD" or response.status in (204, 304):
                if length is not None:
                    handler.send_header("Content-Length", length)
                handler.end_headers()
                write = handler.wfile.write
            else:
                handler.send_chunked()
                write = handler.write_chunk
            if method == "HEAD":
                return
            while data := response.read1(64 * 1024):
                write(data)
            if write == handler.write_chunk:
                write(b"")
        finally:
            connection.close()

    def _ask(self, request: Request) -> tuple:
        """Navidrome's answer to this request, ready for additions."""
        data = urllib.parse.urlencode(request.pairs).encode()
        target = urllib.parse.urlsplit(NAVIDROME_URL)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=60)
        try:
            headers = {"Content-Type": "application/x-www-form-urlencoded",
                       "User-Agent": request.handler.headers.get("User-Agent", "")}
            for name in ("X-Forwarded-For", "X-Real-IP", "Cookie"):
                if request.handler.headers.get(name):
                    headers[name] = request.handler.headers[name]
            connection.request("POST", f"/rest/{request.endpoint}", data, headers)
            response = connection.getresponse()
            return response.status, response.read(), response.getheader("Content-Type", "")
        except OSError as exc:
            raise Unavailable(f"Navidrome: {exc}") from exc
        finally:
            connection.close()

    def _extended(self, request: Request):
        status, raw, content_type = self._ask(request)
        try:
            answer = formats.Answer(raw, request.form) if status == 200 else None
        except (ValueError, KeyError, formats.ET.ParseError):
            answer = None
        if answer and answer.ok:
            try:
                getattr(self, "_extend_" + request.endpoint)(request, answer)
                raw = answer.data()
            except (Unavailable, Rejected) as exc:  # the library itself still works without the catalog
                log.info("%s: %s", request.endpoint, exc)
        request.handler.send_data(status, raw, content_type)

    # --- Additions to answers about the library ---

    def _extend_search3(self, request: Request, answer, section: str = "searchResult3"):
        # An empty search means "list everything"; apps use it to copy the whole library.
        query = request.get("query").strip().strip('"*').strip()
        if len(query) < 2:
            return

        def count(name, limit):
            return 0 if request.number(f"{name}Offset", 0) else min(request.number(f"{name}Count", 20), limit)

        found = catalog.search(query, count("artist", 5), count("album", 12), count("song", 25))
        old = section == "searchResult2"
        artists = {fold(item.get("name", "")) for item in answer.items(section, "artist")}
        answer.extend(section, "artist", [formats.artist(item) for item in found["artists"] if fold(item["name"]) not in artists])
        albums = {(fold(item.get("name") or item.get("title") or item.get("album") or ""), fold(item.get("artist", "")))
                  for item in answer.items(section, "album")}
        answer.extend(section, "album", [(formats.album_child if old else formats.album)(item) for item in found["albums"]
                                         if (fold(item["title"]), fold(item["artist"])) not in albums])
        present = answer.items(section, "song")
        songs = {(fold(item.get("title", "")), fold(item.get("artist", ""))) for item in present}
        ids = {item.get("id") for item in present}
        extra = []
        for item in found["songs"]:
            key = (fold(item["title"]), fold(item["artist"]))
            row = self.downloads.store.get(item["id"])
            if key in songs or (row and row["song"] and row["song"] in ids):
                continue
            songs.add(key)
            extra.append(formats.song(item, self.settings.expected))
        answer.extend(section, "song", extra)

    def _extend_search2(self, request: Request, answer):
        self._extend_search3(request, answer, "searchResult2")

    def _extend_getAlbum(self, request: Request, answer):
        """Show the missing songs of an album that Songwell has started, so that it can be completed."""
        row = self.downloads.store.one("SELECT album_id FROM songs WHERE song_album = ? AND album_id != '' LIMIT 1",
                                       request.get("id"))
        if not row:
            return
        present = answer.items("album", "song")
        titles = {fold(item.get("title", "")) for item in present}
        numbers = {(int(item.get("discNumber") or 1), int(item.get("track") or 0)) for item in present}
        missing = [item for item in catalog.album_tracks(row["album_id"])
                   if fold(item["title"]) not in titles and (item["disc"], item["track"]) not in numbers]
        if missing:
            answer.extend("album", "song", [formats.song(item, self.settings.expected) for item in missing])
            answer.sort_songs("album")
            songs = answer.items("album", "song")
            answer.set("album", songCount=len(songs), duration=sum(int(item.get("duration") or 0) for item in songs))

    def _extend_getArtist(self, request: Request, answer):
        """Show the whole discography of an artist, not only the albums in the library."""
        name = answer.value("artist", "name")
        if not name or name.startswith("["):  # [Unknown Artist]
            return
        found = self.artists.get(name)
        if found is None:
            found = self.artists.put(name, catalog.find_artist(name) or {})
        if not found:
            return
        present = {fold(item.get("name", "")) for item in answer.items("artist", "album")}
        extra = [item for item in catalog.artist_albums(found["id"]) if fold(item["title"]) not in present]
        answer.extend("artist", "album", [formats.album(item) for item in extra])
        answer.set("artist", albumCount=len(present) + len(extra))

    # --- Requests about catalog entries ---

    def _song(self, track: dict) -> dict:
        return formats.song(track, self.settings.expected)

    def _album_songs(self, album_id: str) -> list:
        """The songs of a catalog album; those that are in the library already get their real id."""
        entries = []
        for track in catalog.album_tracks(album_id):
            entry = self._song(track)
            row = self.downloads.store.get(track["id"])
            if row and row["state"] == "done" and row["song"]:
                entry["id"] = row["song"]
            entries.append(entry)
        return entries

    def _do_getSong(self, request: Request):
        self._reply(request, song=self._song(catalog.track(self._id(request, SONG))))

    def _do_getAlbum(self, request: Request):
        item = catalog.album(self._id(request, ALBUM))
        self._reply(request, album={**formats.album(item), "song": self._album_songs(item["id"])})

    def _do_getArtist(self, request: Request):
        item = catalog.artist(self._id(request, ARTIST))
        albums = catalog.artist_albums(item["id"])
        self._reply(request, artist={**formats.artist(item), "albumCount": len(albums), "album": [formats.album(a) for a in albums]})

    def _do_getMusicDirectory(self, request: Request):
        value = request.get("id")
        if value.startswith(ALBUM):
            item = catalog.album(self._id(request, ALBUM))
            self._reply(request, directory={"id": value, "name": item["title"], "child": self._album_songs(item["id"])})
        else:
            item = catalog.artist(self._id(request, ARTIST))
            self._reply(request, directory={"id": value, "name": item["name"],
                                            "child": [formats.album_child(a) for a in catalog.artist_albums(item["id"])]})

    def _do_getArtistInfo(self, request: Request):
        self._reply(request, artistInfo={})

    def _do_getArtistInfo2(self, request: Request):
        self._reply(request, artistInfo2={})

    def _do_getAlbumInfo(self, request: Request):
        self._reply(request, albumInfo={})

    _do_getAlbumInfo2 = _do_getAlbumInfo

    def _do_getSimilarSongs(self, request: Request):
        self._reply(request, similarSongs={"song": self._similar(request)})

    def _do_getSimilarSongs2(self, request: Request):
        self._reply(request, similarSongs2={"song": self._similar(request)})

    def _similar(self, request: Request) -> list:
        value = request.get("id")
        if value.startswith(SONG):
            artist = catalog.track(self._id(request, SONG))["artist_id"]
        elif value.startswith(ALBUM):
            artist = catalog.album(self._id(request, ALBUM))["artist_id"]
        else:
            artist = self._id(request, ARTIST)
        return [self._song(track) for track in catalog.artist_top(artist, request.number("count", 20))]

    def _do_getTopSongs(self, request: Request):
        tracks = catalog.artist_top(self._id(request, ARTIST, "artistId" if request.get("artistId") else "id"), request.number("count", 20))
        self._reply(request, topSongs={"song": [self._song(track) for track in tracks]})

    def _do_getLyricsBySongId(self, request: Request):
        self._reply(request, lyricsList={})

    def _do_getCoverArt(self, request: Request):
        value = request.get("id")
        size = request.number("size", 0)
        if value.startswith(ARTIST):
            data, content_type = catalog.image("artist", self._id(request, ARTIST), size)
        else:
            album = catalog.track(self._id(request, SONG))["album_id"] if value.startswith(SONG) else self._id(request, ALBUM)
            data, content_type = catalog.image("album", album, size)
        request.handler.send_data(200, data, content_type, {"Cache-Control": "private, max-age=604800"})

    @staticmethod
    def _id(request: Request, prefix: str, key: str = "id") -> str:
        value = next((v for v in request.all(key) if v.startswith(PREFIX)), "")
        if not value.startswith(prefix):
            raise Rejected("this kind of entry is not supported here")
        return catalog.number(value[len(prefix):])

    # --- Playing ---

    @staticmethod
    def _listener(request: Request) -> tuple:
        return request.get("u"), request.get("c"), request.get("apiKey")

    def _continue(self, request: Request) -> bool:
        """Some apps read a song in pieces. The file in the library differs from the one that was played during the
        download, so an app that has started with the first one gets the rest of it as well."""
        value = request.get("id")
        job = self.downloads.jobs.get(value[len(SONG):]) if value.startswith(SONG) else None
        if not job or job.state != "done" or not request.handler.headers.get("Range") or self._listener(request) not in job.listeners:
            return False
        self._user(request)
        try:
            streaming.send_original(request.handler, job)
        except (FileNotFoundError, TypeError):
            return False
        except streaming.GaveUp:
            request.handler.close_connection = True
        return True

    def _play(self, request: Request, track_id: str, form: str, max_rate: int, offset: int = 0):
        handler = request.handler
        if handler.command == "HEAD":  # only a question, so nothing is downloaded
            handler.send_data(200, b"", FORMATS[self.settings.expected])
            return
        job = self._want(request, track_id, NOW)
        try:
            if streaming.wait_for_source(job) == "partial":
                try:
                    if streaming.wants_original(job, form, max_rate, offset):
                        job.listeners.add(self._listener(request))
                        streaming.send_original(handler, job)
                    else:
                        streaming.send_converted(handler, job, form, max_rate, offset)
                    return
                except (TypeError, FileNotFoundError):
                    # The source has just disappeared: either the song is finished or another file is tried.
                    if handler.answered or streaming.wait_for_source(job) != "done":
                        raise streaming.GaveUp("the download was interrupted") from None
            real = self.downloads.located(track_id)
            if not real:
                raise streaming.GaveUp("the song is being added to the library, please try again in a moment")
            pairs = request.login + [("id", real)]
            pairs += [("format", form)] if form else []
            pairs += [("maxBitRate", str(max_rate))] if max_rate else []
            pairs += [("timeOffset", str(offset))] if offset else []
            request.endpoint, request.pairs, request.raw_path, request.is_form = "stream", pairs, None, False
            self.forward(request)
        except streaming.GaveUp as exc:
            log.info("%s: %s", job.track["title"], exc)
            if handler.answered:
                handler.close_connection = True
            else:  # apps retry after 503, but take a Subsonic error for a broken song
                handler.send_data(503, str(exc).encode(), "text/plain; charset=utf-8", {"Retry-After": "5"})

    def _do_stream(self, request: Request):
        self._play(request, self._id(request, SONG), request.get("format").lower(), request.number("maxBitRate", 0),
                   request.number("timeOffset", 0))

    def _do_download(self, request: Request):
        self._play(request, self._id(request, SONG), "raw", 0)

    def _do_getTranscodeDecision(self, request: Request):
        """Apps with this extension ask first how a song can be played. The file is not known yet, so the answer
        only depends on what the app can do."""
        track = catalog.track(self._id(request, SONG, "mediaId"))
        self._want(request, track["id"], NOW)  # a head start: the app plays the song right after this question
        try:
            client = json.loads(request.body)
        except ValueError as exc:
            raise Rejected("invalid JSON request body") from exc
        limit = int(client.get("maxAudioBitrate") or 0) // 1000
        playable = {item.lower() for profile in client.get("directPlayProfiles") or []
                    for item in (profile.get("containers") or ["*"])}
        kind = self.settings.expected
        bits = {"flac": 900_000, "mp3": 320_000}.get(kind, 130_000)
        source = {"protocol": "http", "container": kind, "codec": "aac" if kind == "m4a" else kind,
                  "audioBitrate": bits, "audioChannels": 2, "audioSamplerate": 44100}
        # Any of these formats may turn up, so the app has to know all of them.
        known = {"flac", "mp3"} <= playable and (self.settings["source"] == "soulseek" or bool(playable & {"m4a", "mp4", "aac"}))
        direct = ("*" in playable or known) and (not limit or limit >= bits // 1000)
        rate = min(int(client.get("maxTranscodingAudioBitrate") or 0) // 1000 or 256, limit or 320, 320)
        offered = [(p.get("audioCodec") or p.get("container") or "").lower() for p in client.get("transcodingProfiles") or []]
        form = next((name for name in offered if name in ("opus", "mp3")), "")
        decision = {"canDirectPlay": direct, "canTranscode": bool(form), "sourceStream": source,
                    "transcodeParams": f"sw.{form or 'raw'}.{rate}"}
        if form:
            decision["transcodeStream"] = {"protocol": "http", "container": "ogg" if form == "opus" else "mp3", "codec": form,
                                           "audioBitrate": rate * 1000, "audioChannels": 2,
                                           "audioSamplerate": 48000 if form == "opus" else 44100}
        self._reply(request, transcodeDecision=decision)

    def _do_getTranscodeStream(self, request: Request):
        match = re.fullmatch(r"sw\.(raw|opus|mp3)\.(\d{1,3})", request.get("transcodeParams"))
        if not match:
            raise Rejected("invalid transcodeParams")
        form, rate = match.groups()
        self._play(request, self._id(request, SONG, "mediaId"), form, 0 if form == "raw" else int(rate), request.number("offset", 0))

    # --- Wishes that need the song in the library first ---

    def _later(self, request: Request, tracks: list, action):
        """Download the songs, then call action(translate) once, where translate maps catalog ids to real ids."""
        jobs = [self._want(request, track, SOON if len(tracks) == 1 else LATER) for track in dict.fromkeys(tracks)]

        def work():
            deadline = time.monotonic() + WAIT_SECONDS
            for job in jobs:
                with job.changed:
                    job.changed.wait_for(lambda job=job: job.over, max(0, deadline - time.monotonic()))
            known = {}
            for job in jobs:
                try:
                    known[SONG + job.id] = self.downloads.located(job.id)
                except Unavailable:
                    pass
            try:
                action(lambda value: known.get(value) if value.startswith(PREFIX) else value)
            except (Unavailable, Rejected) as exc:
                log.warning("%s: %s", request.endpoint, exc)

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _check(reply: dict):
        if reply.get("status") != "ok":
            raise Rejected(reply.get("error", {}).get("message", "Navidrome refused the request"))
        return reply

    def _do_star(self, request: Request):
        ids = [value for key in ("id", "albumId", "artistId") for value in request.all(key)]
        if any(value.startswith(ARTIST) for value in ids):
            raise Rejected("add a song or an album of this artist first")
        own = [(key, value) for key, value in request.pairs if key in ("id", "albumId", "artistId") and not value.startswith(PREFIX)]
        if own:
            self._check(subsonic("star", request.login + own))
        songs = [catalog.number(value[len(SONG):]) for value in ids if value.startswith(SONG)]
        if songs:
            def star(real):
                found = [("id", real(SONG + song)) for song in songs if real(SONG + song)]
                if found:
                    self._check(subsonic("star", request.login + found))
            self._later(request, songs, star)
        for value in dict.fromkeys(value for value in ids if value.startswith(ALBUM)):
            album_id = catalog.number(value[len(ALBUM):])
            tracks = [track["id"] for track in catalog.album_tracks(album_id)]

            def star_album(real, tracks=tracks):  # pylint: disable=unused-argument
                row = next((r for r in map(self.downloads.store.get, tracks) if r and r["song_album"]), None)
                if row:
                    self._check(subsonic("star", request.login + [("albumId", row["song_album"])]))
            self._later(request, tracks, star_album)
        self._reply(request)

    def _do_unstar(self, request: Request):
        self._reply(request)

    def _do_setRating(self, request: Request):
        song = self._id(request, SONG)

        def rate(real):
            if real(SONG + song):
                self._check(subsonic("setRating", request.login + [("id", real(SONG + song)), ("rating", request.get("rating"))]))
        self._later(request, [song], rate)
        self._reply(request)

    def _do_scrobble(self, request: Request):
        """Report plays as soon as the song is in the library. Never starts a download by itself."""
        songs = [value[len(SONG):] for value in request.all("id") if value.startswith(SONG)]
        with self.downloads.lock:
            running = [song for song in songs if song in self.downloads.jobs]
        if request.get("submission", "true").lower() == "true" and running:
            stamp = request.get("time") or str(int(time.time() * 1000))

            def report(real):
                for song in running:
                    if real(SONG + song):
                        self._check(subsonic("scrobble", request.login + [("id", real(SONG + song)), ("time", stamp)]))
            self._later(request, running, report)
        self._reply(request)

    def _do_reportPlayback(self, request: Request):
        self._reply(request)

    def _do_createPlaylist(self, request: Request):
        if request.get("playlistId"):  # this replaces the whole content, so do it once everything is there
            def replace(real):
                songs = [("songId", real(value)) for value in request.all("songId") if real(value)]
                self._check(subsonic("createPlaylist", request.login + [("playlistId", request.get("playlistId")), *songs]))
            self._later(request, self._wanted(request, "songId"), replace)
            self._reply(request)
            return
        reply = self._check(subsonic("createPlaylist", request.login + [("name", request.get("name"))]))
        playlist = reply.get("playlist", {})

        def fill(real):
            songs = [("songIdToAdd", real(value)) for value in request.all("songId") if real(value)]
            if songs:
                self._check(subsonic("updatePlaylist", request.login + [("playlistId", playlist["id"]), *songs]))
        self._later(request, self._wanted(request, "songId"), fill)
        self._reply(request, playlist=playlist)

    def _do_updatePlaylist(self, request: Request):
        now = [(key, value) for key, value in request.pairs if key != "songIdToAdd" and key != "f"]
        self._check(subsonic("updatePlaylist", now))

        def add(real):
            songs = [("songIdToAdd", real(value)) for value in request.all("songIdToAdd") if real(value)]
            if songs:
                self._check(subsonic("updatePlaylist", request.login + [("playlistId", request.get("playlistId")), *songs]))
        self._later(request, self._wanted(request, "songIdToAdd"), add)
        self._reply(request)

    @staticmethod
    def _wanted(request: Request, key: str) -> list:
        return [catalog.number(value[len(SONG):]) for value in request.all(key) if value.startswith(SONG)]

    def _do_savePlayQueue(self, request: Request):
        """Save the part of the queue that Navidrome knows."""
        pairs = [(key, value) for key, value in request.pairs if key != "f" and not value.startswith(PREFIX)]
        if any(key == "id" for key, _ in pairs) and any(key == "current" for key, _ in pairs):
            subsonic("savePlayQueue", pairs)
        self._reply(request)

    def _do_savePlayQueueByIndex(self, request: Request):
        self._reply(request)

    def _do_createBookmark(self, request: Request):
        self._reply(request)

    _do_deleteBookmark = _do_createBookmark

