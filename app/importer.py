"""Checks finished downloads, writes clean tags and sorts the files into the music folder."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse

import catalog
from common import LYRICS_URL, MUSIC_DIR, Rejected, Unavailable, fetch
from matching import extension


def safe_name(text: str, fallback: str = "Unknown") -> str:
    """A file name that works on Linux, Windows and network shares."""
    text = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", text).strip().strip(".").strip()
    while len(text.encode()) > 120:
        text = text[:-1]
    return text.strip() or fallback


def target_path(track: dict, kind: str) -> str:
    """Path inside the music folder: Artist/Album (Year)/1-04 Title.flac"""
    album = track.get("album") or "Singles"
    year = (track.get("date") or "")[:4]
    folder = safe_name(album) + (f" ({year})" if year.isdigit() and year != "0000" else "")
    prefix = f"{track['track']:02d} " if track.get("track") else ""
    if prefix and (track.get("disc") or 1) > 1:
        prefix = f"{track['disc']}-{prefix}"
    return "/".join((safe_name(track.get("album_artist") or track["artist"]), folder, f"{prefix}{safe_name(track['title'])}.{kind}"))


def probe(path: str) -> dict:
    command = ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
               "format=duration,bit_rate:stream=codec_name,duration", "-of", "json", "file:" + path]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=True)
        data = json.loads(result.stdout)
        return {"codec": data["streams"][0]["codec_name"], "duration": float(data["format"].get("duration") or 0)}
    except (subprocess.SubprocessError, ValueError, KeyError, IndexError) as exc:
        raise Rejected("the file is not playable") from exc


def verify(path: str, track: dict):
    """Refuse files that are something else than their name says."""
    info = probe(path)
    expected = track.get("duration") or 0
    if expected and abs(info["duration"] - expected) > max(8, expected * 0.04):
        raise Rejected(f"the length is wrong ({info['duration']:.0f}s instead of {expected}s)")
    allowed = {"flac": {"flac"}, "mp3": {"mp3"}, "m4a": {"aac", "alac"}, "ogg": {"vorbis", "opus"}, "opus": {"opus"}}
    if info["codec"] not in allowed[extension(path)]:
        raise Rejected(f"unexpected format {info['codec']}")


def tags(track: dict) -> dict:
    values = {
        "title": track["title"], "artist": "; ".join(track["artists"]), "album": track.get("album"),
        "album_artist": track.get("album_artist") or track["artist"], "date": track.get("date"),
        "track": str(track["track"]) if track.get("track") else "", "disc": str(track.get("disc") or 1),
        "genre": track.get("genre"), "isrc": track.get("isrc"),
    }
    return {key: value for key, value in values.items() if value}


def add(path: str, track: dict, lyrics: bool = True) -> str:
    """Move a checked file into the library and return its path inside the music folder.

    The audio data is copied unchanged; only the tags are new.
    """
    kind = extension(path)
    relative = target_path(track, kind)
    target = os.path.join(MUSIC_DIR, relative)
    folder = os.path.dirname(target)
    os.makedirs(folder, exist_ok=True)
    # Navidrome ignores names that start with a dot, so it never sees an unfinished file.
    temporary = os.path.join(folder, f".songwell-{track['id']}.{kind}")
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", "file:" + path, "-map", "0:a:0", "-c", "copy",
               "-map_metadata", "-1", "-map_chapters", "-1"]
    for key, value in tags(track).items():
        command += ["-metadata", f"{key}={value}"]
        if kind in ("ogg", "opus"):
            command += ["-metadata:s:a:0", f"{key}={value}"]
    if kind == "mp3":
        command += ["-id3v2_version", "4", "-write_id3v1", "0"]
    if kind == "m4a":
        command += ["-movflags", "+faststart"]
    try:
        subprocess.run([*command, "file:" + temporary], capture_output=True, timeout=300, check=True)
        os.replace(temporary, target)
    except subprocess.SubprocessError as exc:
        detail = (getattr(exc, "stderr", b"") or b"").decode("utf-8", "replace").strip()[-200:]
        raise Rejected(f"tagging failed: {detail}") from exc
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    cover = os.path.join(folder, "cover.jpg")
    if track.get("album_id") and not os.path.exists(cover):
        try:
            save(cover, catalog.image("album", track["album_id"])[0])
        except (Rejected, Unavailable, OSError):
            pass  # Navidrome shows a placeholder
    if lyrics:
        try:
            text = find_lyrics(track)
            if text:
                save(os.path.splitext(target)[0] + ".lrc", text.encode())
        except (OSError, ValueError):
            pass
    return relative


def save(path: str, data: bytes):
    with open(path + ".part", "wb") as handle:
        handle.write(data)
    os.replace(path + ".part", path)


def find_lyrics(track: dict) -> str:
    """Synced lyrics from LRCLIB, a free and open lyrics database."""
    query = urllib.parse.urlencode({"track_name": track["title"], "artist_name": track["artist"],
                                    "album_name": track.get("album", ""), "duration": track.get("duration", 0)})
    return json.loads(fetch(f"{LYRICS_URL}/api/get?{query}", timeout=10)[0]).get("syncedLyrics") or ""


def remove_download(folder: str, base: str):
    """Delete what is left of a download."""
    path = os.path.join(base, "downloads", folder)
    if folder and os.path.basename(folder) == folder:
        shutil.rmtree(path, ignore_errors=True)
