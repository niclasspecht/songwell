"""Finds the file that really is the wanted song among many Soulseek search results."""
from __future__ import annotations

import re

from common import fold

FORMATS = {"flac": "audio/flac", "mp3": "audio/mpeg", "m4a": "audio/mp4", "ogg": "audio/ogg", "opus": "audio/ogg"}
MAX_BYTES = 400 * 1024 * 1024

# A file with one of these words is another recording, unless the wanted title has the word as well.
OTHER_VERSIONS = {
    "live", "remix", "rmx", "karaoke", "instrumental", "acoustic", "cover", "tribute", "demo", "nightcore", "slowed",
    "sped", "8d", "mashup", "bootleg", "extended", "edit", "acapella", "reprise", "remake", "medley", "snippet", "preview",
}
FEATURING = re.compile(r"[(\[]?\b(?:feat|ft|featuring|with)\b\.?[^)\]]*[)\]]?", re.I)


def words(text: str) -> set:
    return set(fold(text).split())


def plain_title(title: str) -> str:
    """The title without '(feat. …)' because many file names leave it out."""
    return FEATURING.sub(" ", title).strip() or title


def extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def score(track: dict, item: dict, response: dict, quality: str = "lossless"):
    """Points for one file, or None if it cannot be the wanted song."""
    kind = extension(item["filename"])
    size = item.get("size") or 0
    if kind not in FORMATS or not 200_000 < size < MAX_BYTES or item.get("isLocked"):
        return None

    parts = re.split(r"[\\/]", item["filename"])
    name = words(parts[-1].rsplit(".", 1)[0])
    path = words(" ".join(parts))
    title = words(plain_title(track["title"]))
    if not title:
        title = set(plain_title(track["title"]).casefold().split())
        name = path = set(" ".join(parts).casefold().replace(".", " ").split())
    if not title <= name:
        # Accept a missing version note such as "(Remastered 2011)", but never a missing title.
        if not words(plain_title(track["short"])) <= name or not (title - name).isdisjoint(OTHER_VERSIONS):
            return None
    artists = [words(artist) for artist in [track["artist"], *track.get("artists", [])]]
    if not any(artist and artist <= path for artist in artists):
        return None
    wanted = words(track["title"]) | words(track.get("album", "")) | set().union(*artists)
    if (name & OTHER_VERSIONS) - wanted:
        return None

    points = 0.0
    length, duration = item.get("length") or 0, track.get("duration") or 0
    if length and duration:
        difference = abs(length - duration)
        if difference > max(8, duration * 0.04):
            return None
        points += 30 - 3 * difference
    if path & {"live", "karaoke", "remixes"} and not wanted & {"live", "karaoke", "remixes"}:
        points -= 25

    album = words(track.get("album", ""))
    if album:
        points += 25 * len(album & path) / len(album)
    points -= min(10, len(name - wanted - {str(n) for n in range(100)} - {f"{n:02d}" for n in range(100)}))

    seconds = length or duration
    rate = item.get("bitRate") or (size * 8 / 1000 / seconds if seconds else 0)
    if kind == "flac":
        if seconds and size * 8 / 1000 / seconds < 250:
            return None  # far too small for lossless audio, so it is broken or incomplete
        points += 60 if quality == "lossless" else 5
        if (item.get("bitDepth") or 16) > 16 or (item.get("sampleRate") or 44100) > 48000:
            points -= 15  # several times the size without an audible difference
    else:
        if rate and rate < 120:
            return None
        points += 25 * min(rate or 128, 320) / 320 + (25 if quality == "high" else 0)
        points += {"mp3": 5, "m4a": 2}.get(kind, 0)

    if response.get("hasFreeUploadSlot"):
        points += 30
    points -= min(30, (response.get("queueLength") or 0) * 2)
    points += min(20, (response.get("uploadSpeed") or 0) / 250_000)
    return points


def rank(track: dict, responses: list, quality: str = "lossless") -> list:
    """The best files first, at most one per user."""
    best: dict = {}
    for response in responses:
        user = response.get("username")
        for item in response.get("files") or []:
            points = score(track, item, response, quality)
            if user and points is not None and points > best.get(user, (float("-inf"),))[0]:
                best[user] = (points, {"username": user, "filename": item["filename"], "size": item["size"]})
    return [entry[1] for entry in sorted(best.values(), key=lambda entry: -entry[0])]


def search_words(text: str) -> str:
    """Words as they appear in file names. Every single one must match, so '&' and 'and' are left out."""
    found = re.findall(r"\w+", text.replace("_", " ").casefold())
    return " ".join(word for word in found if word != "and") or " ".join(found)


def queries(track: dict) -> list:
    """Search texts to try one after another."""
    artist, title = search_words(track["artist"]), search_words(plain_title(track["title"]))
    short = search_words(plain_title(track["short"]))
    result = [f"{artist} {short}", f"{artist} {title}"]
    # Some people write 'Beyoncé' and others 'Beyonce'.
    result.insert(1, f"{fold(artist)} {fold(short)}")
    if track.get("album"):
        result.append(f"{short} {search_words(plain_title(track['album']))}")
    # The network hides some artist names; a wildcard for the first letter still finds them.
    if len(artist) > 3:
        result.append("*" + artist[1:] + " " + short)
    return [text for text in dict.fromkeys(" ".join(q.split()) for q in result) if len(text) > 2]
