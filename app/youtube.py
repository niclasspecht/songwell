"""Fetches songs from YouTube, or from SoundCloud if YouTube has nothing or refuses, with the program yt-dlp."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import signal
import subprocess
import threading
import time

import matching
from common import QJS, STATE_DIR, YTDLP, Rejected, Unavailable
from importer import probe

log = logging.getLogger("songwell")
REFUSED = re.compile(r"not a bot|HTTP Error 429|HTTP Error 403|rate-limited", re.I)
REST_SECONDS = 1800  # leave YouTube alone for a while after it has refused this server
# The first way needs no JavaScript and is twice as fast. The second one is slower, but maintained most carefully.
WAYS = (["--extractor-args", "youtube:player_client=visionos"], [])
SOURCES = {
    "YouTube": ("ytsearch10:", re.compile(r"https://www\.youtube\.com/watch\?v=[\w-]{11}"),
                "140/bestaudio[ext=m4a]/bestaudio[protocol^=http]/bestaudio"),
    "SoundCloud": ("scsearch10:", re.compile(r"https://(?:api\.)?soundcloud\.com/[\w%:/.-]+"),
                   "bestaudio[ext=mp3][protocol^=http]/bestaudio"),
}
CODECS = {"aac": "m4a", "alac": "m4a", "opus": "opus", "mp3": "mp3", "vorbis": "ogg"}
slots = threading.Semaphore(2)  # whole albums are fetched calmly
refused_until = 0.0


def available() -> bool:
    return os.access(YTDLP, os.X_OK)


def refused() -> bool:
    return time.monotonic() < refused_until


def run(arguments: list, seconds: float, cancelled=lambda: False) -> str:
    """Run yt-dlp and return its output. Raises Rejected with the reason."""
    command = [YTDLP, "--ignore-config", "--no-warnings", "--no-progress", "--no-playlist", "--socket-timeout", "10",
               "--cache-dir", os.path.join(STATE_DIR, "yt-dlp"), "--js-runtimes", f"quickjs:{QJS}", *arguments]
    try:
        # pylint: disable=consider-using-with
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, errors="replace", start_new_session=True)
    except OSError as exc:
        raise Unavailable(f"yt-dlp cannot be started: {exc}") from exc
    deadline = time.monotonic() + seconds
    while True:
        try:
            output, errors = process.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if cancelled() or time.monotonic() > deadline:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise Rejected("cancelled" if cancelled() else "the answer took too long") from None
    if process.returncode:
        lines = [line for line in errors.splitlines() if line.startswith("ERROR")] or errors.splitlines() or ["unknown error"]
        raise Rejected(re.sub(r"^ERROR: (\[[^]]*\] )?", "", lines[-1])[:200])
    return output


def search(track: dict, source: str, cancelled=lambda: False) -> list:
    """Recordings that really are the wanted song, best first."""
    prefix, address, _ = SOURCES[source]
    artist, title = matching.search_words(track["artist"]), matching.search_words(matching.plain_title(track["title"]))
    output = run(["--flat-playlist", "--dump-single-json", "--", f"{prefix}{artist} {title}{' audio' if source == 'YouTube' else ''}"],
                 25, cancelled)
    try:
        entries = json.loads(output).get("entries") or []
    except ValueError as exc:
        raise Unavailable(f"{source}: unexpected answer") from exc
    found = []
    for rank, entry in enumerate(entries):
        points = matching.score_recording(track, entry or {})
        if points is not None and address.fullmatch(entry.get("url") or ""):
            found.append((points - rank + math.log10((entry.get("view_count") or 0) + 1), entry["url"]))
    return [url for _, url in sorted(found, reverse=True)]


def download(url: str, folder: str, source: str, cancelled=lambda: False) -> str:
    """Load the sound of one page and return a clean audio file. Nothing is converted, so nothing gets worse."""
    global refused_until  # pylint: disable=global-statement
    error = ""
    os.makedirs(folder, exist_ok=True)
    for way in WAYS if source == "YouTube" else WAYS[1:]:
        try:
            run([*way, "--format", SOURCES[source][2], "--fixup", "never", "--no-part", "--max-filesize", "200M",
                 "--output", os.path.join(folder, "loaded.%(ext)s"), "--", url], 90, cancelled)
            break
        except Rejected as exc:
            error = str(exc)
            if cancelled():
                raise
            if source == "YouTube":
                log.info("YouTube: %s", error)
    else:
        if source == "YouTube" and REFUSED.search(error):
            refused_until = time.monotonic() + REST_SECONDS
            raise Unavailable("YouTube refuses requests from this server at the moment")
        raise Rejected(f"{source}: {error}")
    loaded = [entry.path for entry in os.scandir(folder) if entry.name.startswith("loaded.")]
    if not loaded:
        raise Rejected(f"{source}: the file is missing")
    return repack(loaded[0], folder)


def repack(path: str, folder: str) -> str:
    """Put the unchanged sound into a file that every player understands from the first byte on."""
    codec = probe(path)["codec"]
    if codec not in CODECS:
        raise Rejected(f"unexpected format {codec}")
    target = os.path.join(folder, "song." + CODECS[codec])
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", "file:" + path, "-map", "0:a:0", "-c", "copy", "-map_metadata", "-1"]
    if CODECS[codec] == "m4a":
        command += ["-movflags", "+faststart"]
    try:
        subprocess.run([*command, "file:" + target], capture_output=True, timeout=120, check=True)
    except subprocess.SubprocessError as exc:
        raise Rejected("the file is damaged") from exc
    os.unlink(path)
    return target


def sources() -> list:
    """Where to look now."""
    if not available():
        return []
    return ["SoundCloud"] if refused() else ["YouTube", "SoundCloud"]
