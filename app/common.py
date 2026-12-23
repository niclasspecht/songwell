"""Settings, errors and small helpers shared by all parts of Songwell."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request

VERSION = "0.1.0"
USER_AGENT = f"Songwell/{VERSION}"

NAVIDROME_URL = os.environ.get("NAVIDROME_URL", "http://127.0.0.1:4533")
NAVIDROME_USER = os.environ.get("NAVIDROME_USER", "")
NAVIDROME_PASSWORD = os.environ.get("NAVIDROME_PASSWORD", "")
SLSKD_URL = os.environ.get("SLSKD_URL", "http://127.0.0.1:5030")
SLSKD_API_KEY = os.environ.get("SLSKD_API_KEY", "")
SLSKD_CONFIG = os.environ.get("SLSKD_CONFIG", "/var/lib/songwell/slskd.yml")
CATALOG_URL = os.environ.get("CATALOG_URL", "https://api.deezer.com")
LYRICS_URL = os.environ.get("LYRICS_URL", "https://lrclib.net")
MUSIC_DIR = os.environ.get("MUSIC_DIR", "/srv/songwell/music")
INCOMING_DIR = os.environ.get("INCOMING_DIR", "/srv/songwell/incoming")
STATE_DIR = os.environ.get("STATE_DIR", "/var/lib/songwell")
PORT = int(os.environ.get("PORT", "4534"))
YTDLP = os.environ.get("YTDLP", "/opt/songwell/yt-dlp/yt-dlp")
QJS = os.environ.get("QJS", "/opt/songwell/bin/qjs")
SOULSEEK_PORT = int(os.environ.get("SOULSEEK_PORT", "50300"))

DEFAULTS = {
    "online_search": True,   # add the online catalog to searches in client apps
    "source": "fallback",    # where new songs come from, see SOURCES
    "quality": "lossless",   # lossless: FLAC first, high: MP3 320 first
    "who": "all",            # who may start downloads: all users or admins
    "lyrics": True,          # fetch synced lyrics for new songs
    "min_free_gb": 2.0,      # stop downloading below this
}

SOURCES = {
    "soulseek": "Soulseek only",
    "fallback": "Soulseek, and YouTube for songs that are not there",
    "instant": "play from YouTube at once, but keep the better file from Soulseek",
    "youtube": "YouTube, and Soulseek for songs that are not there",
}


class Rejected(Exception):
    """The request is wrong; trying again will not help."""


class Unavailable(Exception):
    """Another service does not answer right now."""


class Settings:
    """User settings, changed in the web interface and kept in a small JSON file."""

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.values = dict(DEFAULTS)
        try:
            with open(path, encoding="utf-8") as handle:
                self.values.update({k: v for k, v in json.load(handle).items() if k in DEFAULTS})
        except FileNotFoundError:
            pass

    def __getitem__(self, key: str):
        return self.values[key]

    @property
    def expected(self) -> str:
        """The format that new songs will probably have."""
        if self["source"] in ("instant", "youtube"):
            return "m4a"
        return "flac" if self["quality"] == "lossless" else "mp3"

    def update(self, changes: dict):
        checked = {}
        for key, value in changes.items():
            if key in ("online_search", "lyrics"):
                valid = isinstance(value, bool)
            elif key == "source":
                valid = value in SOURCES
            elif key == "quality":
                valid = value in ("lossless", "high")
            elif key == "who":
                valid = value in ("all", "admins")
            elif key == "min_free_gb":
                valid = isinstance(value, (int, float)) and not isinstance(value, bool) and 0.5 <= value <= 100_000
            else:
                valid = False
            if not valid:
                raise Rejected(f"invalid value for {key}")
            checked[key] = value
        with self.lock:
            self.values = {**self.values, **checked}
            write_file(self.path, json.dumps(self.values, indent=1))


class Cache:
    """A small thread-safe cache whose entries expire."""

    def __init__(self, seconds: float, size: int = 2000):
        self.seconds, self.size = seconds, size
        self.lock = threading.Lock()
        self.items: dict = {}

    def get(self, key):
        with self.lock:
            entry = self.items.get(key)
            return entry[1] if entry and entry[0] > time.monotonic() else None

    def put(self, key, value):
        with self.lock:
            self.items.pop(key, None)
            while len(self.items) >= self.size:
                self.items.pop(next(iter(self.items)))
            self.items[key] = (time.monotonic() + self.seconds, value)
        return value


def write_file(path: str, text: str, mode: int = 0o600):
    """Replace a file in one step, so that nobody ever reads half of it."""
    part = path + ".part"
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(part, mode)
    os.replace(part, path)


def fetch(url: str, data: bytes = None, headers: dict = None, method: str = None, timeout: float = 15):
    """Return (body, headers). HTTP errors are raised as urllib.error.HTTPError."""
    request = urllib.request.Request(url, data, {"User-Agent": USER_AGENT, **(headers or {})}, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(), response.headers


def fold(text: str) -> str:
    """Lower case without accents and punctuation: 'Beyoncé – Déjà Vu' -> 'beyonce deja vu'."""
    text = unicodedata.normalize("NFKD", text.replace("ß", "ss").replace("ø", "o").replace("Ø", "O"))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold().replace("&", " and ")
    text = re.sub(r"['’`´]", "", text)
    return " ".join(re.findall(r"\w+", text.replace("_", " ")))
