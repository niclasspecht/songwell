"""Talks to slskd, the Soulseek client that runs next to Songwell."""
from __future__ import annotations

import collections
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import uuid

from common import (INCOMING_DIR, MUSIC_DIR, SLSKD_API_KEY, SLSKD_CONFIG, SLSKD_URL, SOULSEEK_PORT, Rejected, Unavailable,
                    fetch, write_file)

# The Soulseek server bans clients for half an hour when they search more often than about 34 times in 220 seconds.
SEARCHES, SEARCH_WINDOW = 28, 220


class SearchLimit:
    """Spreads searches out. The last few places are kept for songs somebody is waiting for."""

    def __init__(self):
        self.lock = threading.Lock()
        self.times: collections.deque = collections.deque()

    def wait(self, urgent: bool, cancelled=lambda: False):
        allowed = SEARCHES if urgent else SEARCHES - 8
        while not cancelled():
            with self.lock:
                now = time.monotonic()
                while self.times and self.times[0] < now - SEARCH_WINDOW:
                    self.times.popleft()
                if len(self.times) < allowed:
                    self.times.append(now)
                    return
            time.sleep(0.5)


limit = SearchLimit()


def call(method: str, path: str, body=None, timeout: float = 20):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-API-Key": SLSKD_API_KEY, "Content-Type": "application/json"}
    for attempt in range(20):
        try:
            raw = fetch(f"{SLSKD_URL}/api/v0/{path}", data, headers, method, timeout)[0]
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 19:  # slskd accepts one search or download request at a time
                time.sleep(0.25)
                continue
            detail = exc.read()[:200].decode("utf-8", "replace")
            if exc.code in (400, 403, 404):
                raise Rejected(f"slskd: {detail or exc.code}") from exc
            raise Unavailable(f"slskd: {detail or exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise Unavailable(f"slskd: {exc}") from exc


def status() -> dict:
    """{'configured': …, 'connected': …, 'username': …, 'state': …}"""
    login = read_login()
    result = {"configured": bool(login["username"]), "username": login["username"], "share": login["share"],
              "connected": False, "state": "not set up", "files": 0}
    if result["configured"]:
        try:
            server = call("GET", "server", timeout=5)
            result["state"] = server.get("state") or "unknown"
            result["connected"] = bool(server.get("isLoggedIn", "LoggedIn" in result["state"]))
            if login["share"]:
                result["files"] = (call("GET", "application", timeout=5).get("shares") or {}).get("files") or 0
        except (Unavailable, Rejected) as exc:
            result["state"] = str(exc)
    return result


def search(text: str, urgent: bool = False, seconds: float = 12) -> list:
    """Search the network. slskd hands out results only after a search has ended, so it is ended early."""
    limit.wait(urgent)
    search_id = str(uuid.uuid4())
    call("POST", "searches", {
        "id": search_id, "searchText": text, "searchTimeout": 5000, "responseLimit": 150, "fileLimit": 5000,
        "filterResponses": True, "minimumResponseFileCount": 1, "maximumPeerQueueLength": 200,
    })
    started, stopped = time.monotonic(), False
    try:
        while True:
            state = call("GET", f"searches/{search_id}")
            if state.get("isComplete") and state.get("endedAt"):
                break
            waited = time.monotonic() - started
            if waited > seconds + 8:
                break
            files = state.get("fileCount", 0)
            # Good sources answer first. Somebody who is listening should not wait for the stragglers.
            enough = (waited > 2 and files >= 40) or (waited > 3.5 and files > 0) if urgent else waited > 3 and files >= 150
            if not stopped and (waited > seconds or enough):
                call("PUT", f"searches/{search_id}")
                stopped = True
            time.sleep(0.3)
        return call("GET", f"searches/{search_id}/responses") or []
    finally:
        try:
            call("DELETE", f"searches/{search_id}")
        except (Unavailable, Rejected):
            pass


class Download:
    """One file on its way from another user."""

    def __init__(self, candidate: dict, folder: str):
        self.username, self.filename, self.size = candidate["username"], candidate["filename"], candidate["size"]
        self.folder = folder
        self.id = ""
        self.state = ""
        self.bytes = 0
        self.error = ""

    def start(self):
        reply = call("POST", "transfers/downloads/batches", {
            "username": self.username, "files": [{"filename": self.filename, "size": self.size}],
            "options": {"destination": self.folder},
        }, timeout=30)
        failures = reply.get("failures") or []
        transfers = (reply.get("batch") or {}).get("transfers") or []
        if failures or not transfers:
            raise Rejected(failures[0].get("message") if failures else "the download was not accepted")
        self.id = transfers[0]["id"]

    def _path(self) -> str:
        return f"transfers/downloads/{urllib.parse.quote(self.username, safe='')}/{self.id}"

    def refresh(self):
        reply = call("GET", self._path())
        self.state, self.bytes, self.error = reply["state"], reply["bytesTransferred"], reply.get("exception") or ""

    @property
    def finished(self) -> bool:
        return "Completed" in self.state

    @property
    def succeeded(self) -> bool:
        return self.finished and "Succeeded" in self.state

    def cancel(self):
        if not self.id:
            return
        for _ in range(2):  # the first call stops a running download, the second one removes it from the list
            try:
                call("DELETE", self._path() + "?remove=true")
            except (Unavailable, Rejected):
                return
            time.sleep(0.2)

    def partial_file(self):
        """The growing file while the download runs. slskd replaces some characters, so compare letters and digits."""
        def key(text):
            return re.sub(r"[\W_]+", "", text).casefold()

        base = os.path.join(INCOMING_DIR, "incomplete")
        wanted = key(self.username + self.filename)
        try:
            users = [entry.path for entry in os.scandir(base) if entry.is_dir() and key(entry.name) == key(self.username)]
        except OSError:
            return None
        for user in users:
            for folder, _, files in os.walk(user):
                for name in files:
                    path = os.path.join(folder, name)
                    if key(os.path.relpath(path, base)) == wanted:
                        return path
        return None

    def finished_file(self):
        folder = os.path.join(INCOMING_DIR, "downloads", self.folder)
        for base, _, files in os.walk(folder):
            for name in files:
                path = os.path.join(base, name)
                if os.path.getsize(path) == self.size:
                    return path
        return None


# --- Configuration of slskd ---------------------------------------------------

def read_login() -> dict:
    try:
        with open(SLSKD_CONFIG, encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError):
        return {"username": "", "password": "", "share": False}
    soulseek = config.get("soulseek", {})
    return {"username": soulseek.get("username", ""), "password": soulseek.get("password", ""),
            "share": bool(config.get("shares", {}).get("directories"))}


def write_config(username: str, password: str, share: bool):
    """Write slskd.yml. JSON is valid YAML and needs no guesswork about quoting."""
    if username and not re.fullmatch(r"[\x21-\x7e](?:[\x20-\x7e]{0,28}[\x21-\x7e])?", username):
        raise Rejected("the Soulseek name may have up to 30 plain letters, digits and signs")
    if username and not password:
        raise Rejected("the Soulseek password is missing")
    soulseek = {"listen_port": SOULSEEK_PORT, "description": "Songwell"}
    if username:
        soulseek.update(username=username, password=password)
    config = {
        "headless": True,
        "flags": {"no_logo": True, "no_version_check": True, "no_connect": not username},
        "directories": {"incomplete": INCOMING_DIR + "/incomplete", "downloads": INCOMING_DIR + "/downloads"},
        "shares": {"directories": [MUSIC_DIR] if share else [], "filters": [r"\.lrc$", r"\.jpg$"],
                   "cache": {"retention": 360}},  # minutes until new songs are shared as well
        "transfers": {"upload": {"slots": 4}, "download": {"slots": 20, "retry": {"attempts": 1}}},
        "retention": {"search": 60, "transfers": {"download": {"succeeded": 60, "errored": 60, "cancelled": 5, "failed": 60}},
                      "files": {"complete": 1440, "incomplete": 1440}, "logs": 7},
        "web": {
            "port": int(urllib.parse.urlsplit(SLSKD_URL).port or 5030), "ip_address": "127.0.0.1",
            "https": {"disabled": True},
            # The web interface of slskd stays on localhost. The key is also its password.
            "authentication": {"username": "songwell", "password": SLSKD_API_KEY,
                               "api_keys": {"songwell": {"key": SLSKD_API_KEY, "role": "administrator", "cidr": "127.0.0.1/32,::1/128"}}},
        },
        "soulseek": soulseek,
    }
    write_file(SLSKD_CONFIG, json.dumps(config, indent=1), 0o640)


def rescan():
    """Read the shared folders again after sharing was switched on or off. slskd does not do that by itself."""
    for _ in range(5):
        time.sleep(2)  # slskd watches its configuration file
        try:
            call("PUT", "shares")
            return
        except (Unavailable, Rejected):
            pass


def reconnect():
    """Log in again after the name or password has changed."""
    time.sleep(2)  # slskd watches its configuration file
    for method, body in (("DELETE", "new login"), ("PUT", None)):
        try:
            call(method, "server", body)
        except (Unavailable, Rejected):
            pass
