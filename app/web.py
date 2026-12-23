"""Songwell's own web interface: search, downloads and settings. Sign in with a Navidrome account."""
from __future__ import annotations

import collections
import json
import logging
import os
import secrets
import shutil
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie

import catalog
import navidrome
import soulseek
import youtube
from common import MUSIC_DIR, VERSION, Rejected, Settings, Unavailable
from downloads import LATER, SOON, Downloads

log = logging.getLogger("songwell")
SESSION_SECONDS = 14 * 24 * 3600
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC = {
    "": ("index.html", "text/html; charset=utf-8"), "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"), "icon.svg": ("icon.svg", "image/svg+xml"),
}
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
}


class Activity(logging.Handler):
    """Keeps recent messages for the web interface."""

    def __init__(self):
        super().__init__()
        self.items: collections.deque = collections.deque(maxlen=100)

    def emit(self, record):
        self.items.append({"time": int(record.created), "level": record.levelname, "text": record.getMessage()})


class Web:
    def __init__(self, downloads: Downloads, settings: Settings, activity: Activity):
        self.downloads, self.settings, self.activity = downloads, settings, activity
        self.sessions: dict = {}
        self.failures: dict = {}
        self.lock = threading.Lock()

    def handle(self, handler, path: str, query: dict, body: bytes):
        if handler.command in ("GET", "HEAD") and path in STATIC:
            name, content_type = STATIC[path]
            with open(os.path.join(STATIC_DIR, name), "rb") as file:
                handler.send_data(200, file.read(), content_type, {**SECURITY, "Cache-Control": "no-cache"})
            return
        try:
            if path == "api/login" and handler.command == "POST":
                self._login(handler, self._json(handler, body))
                return
            session = self._session(handler)
            if not session:
                self._send(handler, 401, {"error": "please sign in"})
                return
            if handler.command == "POST":
                data = self._json(handler, body)
                action = {"api/logout": self._logout, "api/add": self._add, "api/cancel": self._cancel,
                          "api/settings": self._settings, "api/soulseek": self._soulseek}.get(path)
                result = action(handler, session, data) if action else None
            else:
                if path == "api/cover":
                    kind = "artist" if query.get("kind") == "artist" else "album"
                    data, content_type = catalog.image(kind, query.get("id", ""), 250)
                    handler.send_data(200, data, content_type, {**SECURITY, "Cache-Control": "private, max-age=604800"})
                    return
                action = {"api/status": self._status, "api/search": self._search, "api/album": self._album,
                          "api/artist": self._artist}.get(path)
                result = action(session, query) if action else None
            if action is None:
                self._send(handler, 404, {"error": "not found"})
            else:
                self._send(handler, 200, result or {})
        except Rejected as exc:
            self._send(handler, 400, {"error": str(exc)})
        except Unavailable as exc:
            self._send(handler, 503, {"error": str(exc)})

    # --- Sessions ---

    @staticmethod
    def _json(handler, body: bytes) -> dict:
        # Other websites cannot send this content type here, which protects against forged requests.
        if handler.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise Rejected("JSON expected")
        try:
            data = json.loads(body or b"{}")
        except ValueError as exc:
            raise Rejected("invalid JSON") from exc
        if not isinstance(data, dict):
            raise Rejected("invalid JSON")
        return data

    @staticmethod
    def _send(handler, status: int, data: dict, headers: dict = None):
        handler.send_data(status, json.dumps(data).encode(), "application/json",
                          {**SECURITY, "Cache-Control": "no-store", **(headers or {})})

    def _session(self, handler):
        cookie = SimpleCookie()
        try:
            cookie.load(handler.headers.get("Cookie", ""))
        except Exception:  # pylint: disable=broad-except
            return None
        token = cookie["songwell"].value if "songwell" in cookie else ""
        with self.lock:
            session = self.sessions.get(token)
            return session if session and session["until"] > time.time() else None

    def _login(self, handler, data: dict):
        client = handler.client_ip()
        with self.lock:
            recent = [moment for moment in self.failures.get(client, []) if moment > time.time() - 300]
            self.failures = {key: value for key, value in self.failures.items() if value[-1] > time.time() - 300}
        if len(recent) >= 8:
            raise Rejected("too many failed logins, please wait five minutes")
        try:
            user = navidrome.login(str(data.get("username", "")), str(data.get("password", "")))
        except Rejected:
            with self.lock:
                self.failures[client] = recent + [time.time()]
            raise
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value["until"] > time.time()}
            self.sessions[token] = {"until": time.time() + SESSION_SECONDS, "admin": bool(user.get("isAdmin")),
                                    "name": user.get("username", ""), "token": token}
        secure = "; Secure" if handler.headers.get("X-Forwarded-Proto") == "https" else ""
        self._send(handler, 200, {}, {"Set-Cookie": f"songwell={token}; Path=/well/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}{secure}"})

    def _logout(self, handler, session, data):  # pylint: disable=unused-argument
        with self.lock:
            self.sessions.pop(session["token"], None)

    @staticmethod
    def _admin(session: dict):
        if not session["admin"]:
            raise Rejected("only administrators may do this")

    # --- Actions ---

    def _mark(self, songs: list) -> list:
        """Add what is already here or on its way."""
        for song in songs:
            job = self.downloads.jobs.get(song["id"])
            row = self.downloads.store.get(song["id"])
            song["state"] = job.state if job and not job.over else row["state"] if row else ""
        return songs

    def _search(self, session, query):  # pylint: disable=unused-argument
        text = query.get("q", "").strip()
        if len(text) < 2:
            raise Rejected("please enter at least two letters")
        found = catalog.search(text[:200], 4, 12, 25)
        return {**found, "songs": self._mark([dict(song) for song in found["songs"]])}

    def _album(self, session, query):  # pylint: disable=unused-argument
        return {**catalog.album(query.get("id", "")), "songs": self._mark([dict(s) for s in catalog.album_tracks(query.get("id", ""))])}

    def _artist(self, session, query):  # pylint: disable=unused-argument
        artist = catalog.artist(query.get("id", ""))
        return {**artist, "albums": catalog.artist_albums(artist["id"]),
                "songs": self._mark([dict(song) for song in catalog.artist_top(artist["id"], 10)])}

    def _add(self, handler, session, data):  # pylint: disable=unused-argument
        if self.settings["who"] == "admins":
            self._admin(session)
        if data.get("album"):
            tracks = [catalog.track(track["id"]) for track in catalog.album_tracks(str(data["album"]))]
            priority = LATER
        else:
            tracks, priority = [catalog.track(str(data.get("song", "")))], SOON
        count = 0
        for track in tracks:
            if not self.downloads.located(track["id"]):
                self.downloads.add(track, priority)
                count += 1
        return {"added": count}

    def _cancel(self, handler, session, data):  # pylint: disable=unused-argument
        if self.settings["who"] == "admins":
            self._admin(session)
        self.downloads.cancel(str(data.get("song", "")))

    def _status(self, session, query):  # pylint: disable=unused-argument
        jobs = [job.view() for job in list(self.downloads.jobs.values())]
        disk = shutil.disk_usage(MUSIC_DIR)
        result = {"version": VERSION, "user": session["name"], "admin": session["admin"], "jobs": jobs[::-1],
                  "free": disk.free, "may_add": session["admin"] or self.settings["who"] == "all",
                  "soulseek": soulseek.status(), "youtube": {"ready": youtube.available(), "refused": youtube.refused()},
                  "source": self.settings["source"]}
        if session["admin"]:
            result.update(settings=self.settings.values, activity=list(self.activity.items)[::-1])
        else:
            result["soulseek"].pop("username")
        return result

    def _settings(self, handler, session, data):  # pylint: disable=unused-argument
        self._admin(session)
        self.settings.update(data)

    def _soulseek(self, handler, session, data):  # pylint: disable=unused-argument
        self._admin(session)
        old = soulseek.read_login()
        name = str(data.get("username", "")).strip()
        password = str(data.get("password", "")) or (old["password"] if name == old["username"] else "")
        soulseek.write_config(name, password, bool(data.get("share")))
        if bool(data.get("share")) != old["share"]:
            log.info("Sharing was switched %s", "on" if data.get("share") else "off")
            threading.Thread(target=soulseek.rescan, daemon=True).start()
        if (name, password) != (old["username"], old["password"]):
            log.info("The Soulseek login was changed")
            threading.Thread(target=soulseek.reconnect, daemon=True).start()


def parse_query(query: str) -> dict:
    return dict(urllib.parse.parse_qsl(query))
