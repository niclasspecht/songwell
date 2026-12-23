"""Talks to Navidrome with Songwell's own service account."""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse

from common import NAVIDROME_PASSWORD, NAVIDROME_URL, NAVIDROME_USER, Rejected, Unavailable, fetch


def login(username: str, password: str) -> dict:
    """The answer of Navidrome's login: id, name, isAdmin, token, …"""
    body = json.dumps({"username": username, "password": password}).encode()
    try:
        return json.loads(fetch(f"{NAVIDROME_URL}/auth/login", body, {"Content-Type": "application/json"})[0])
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise Rejected("wrong user name or password") from exc
        if exc.code == 429:
            raise Rejected("too many attempts, please wait a moment") from exc
        raise Unavailable(f"Navidrome: HTTP {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise Unavailable(f"Navidrome: {exc}") from exc


def subsonic(endpoint: str, pairs: list, timeout: float = 30) -> dict:
    """Call the Subsonic API with the given parameters, login included, and return the inner object."""
    data = urllib.parse.urlencode([*pairs, ("f", "json")]).encode()
    try:
        raw = fetch(f"{NAVIDROME_URL}/rest/{endpoint}", data,
                    {"Content-Type": "application/x-www-form-urlencoded"}, timeout=timeout)[0]
        return json.loads(raw)["subsonic-response"]
    except (OSError, ValueError, KeyError) as exc:
        raise Unavailable(f"Navidrome: {exc}") from exc


def service_login() -> list:
    salt = secrets.token_hex(8)
    token = hashlib.md5((NAVIDROME_PASSWORD + salt).encode()).hexdigest()  # demanded by the Subsonic API
    return [("u", NAVIDROME_USER), ("t", token), ("s", salt), ("v", "1.16.1"), ("c", "Songwell")]


class Library:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = ""

    def native(self, path: str, retry: bool = True):
        """Navidrome's own API; it knows the real file paths."""
        if not self.token:
            self.token = login(NAVIDROME_USER, NAVIDROME_PASSWORD)["token"]
        try:
            raw, headers = fetch(f"{NAVIDROME_URL}/api/{path}", headers={"X-ND-Authorization": f"Bearer {self.token}"})
            self.token = headers.get("X-ND-Authorization") or self.token
            return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and retry:
                self.token = ""
                return self.native(path, retry=False)
            if exc.code == 404:
                raise Rejected("not found") from exc
            raise Unavailable(f"Navidrome: HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise Unavailable(f"Navidrome: {exc}") from exc

    def scan(self, folder: str = ""):
        """Read one folder of the music library, or all of it."""
        target = [("target", f"1:{folder}")] if folder else []
        with self.lock:
            for _ in range(60):
                if not subsonic("getScanStatus", service_login()).get("scanStatus", {}).get("scanning"):
                    break
                time.sleep(1)
            subsonic("startScan", service_login() + target, timeout=600)

    def find(self, path: str):
        """The library entry of a file, given its path inside the music folder."""
        query = urllib.parse.urlencode({"path": path, "_start": 0, "_end": 10})
        return next((song for song in self.native(f"song?{query}")
                     if song.get("path") == path and not song.get("missing")), None)

    def get(self, song_id: str):
        """A library entry by its id, or None if it is gone."""
        try:
            song = self.native(f"song/{urllib.parse.quote(song_id, safe='')}")
        except Rejected:
            return None
        return None if song.get("missing") else song

    def wait_for(self, path: str, seconds: float = 45):
        """Scan the folder of a new file and return its entry, or None if Navidrome does not list it in time."""
        self.scan(path.rsplit("/", 1)[0] if "/" in path else "")
        deadline = time.monotonic() + seconds
        while True:
            song = self.find(path)
            if song or time.monotonic() > deadline:
                return song
            time.sleep(1)
