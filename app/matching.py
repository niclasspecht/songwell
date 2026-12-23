"""Finds the file that really is the wanted song among many search results."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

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


# --- Order of search results ---

SMALL_WORDS = {"a", "an", "the", "of", "on", "in", "at", "to", "by", "and", "der", "die", "das", "ein", "eine", "und", "im", "am",
               "von", "la", "le", "les", "el", "los", "de", "du"}


def without_small_words(query: str) -> str:
    """'moonlight on river' finds nothing useful, but 'moonlight river' finds 'Moonlight on the River'."""
    typed = fold(query).split()
    kept = [word for word in typed if word not in SMALL_WORDS]
    return " ".join(kept) if 1 < len(kept) < len(typed) else ""


REMASTER = re.compile(r"[(\[-][^)\]-]*\bremaster(?:ed)?\b[^)\]]*[)\]]?", re.I)


def related(query: str, name: str) -> bool:
    """False for names that have nothing to do with the search, not even with a typing mistake."""
    typed, found = fold(query), fold(name)
    return any(word in found for word in set(typed.split()) - SMALL_WORDS) or SequenceMatcher(None, typed, found).ratio() > 0.5


def relevance(query: str, name: str, more: str = "", weak: str = "", popularity: float = 0) -> float:
    """How well a search result fits: all typed words first, then the closest name, then what most people listen to.

    `more` is the artist and counts like the name, `weak` is the album and counts half. `popularity` goes from 0 to 1.
    """
    typed, title = fold(query).split(), fold(name).split()
    strong, extra = set(title) | set(fold(more).split()), set(fold(weak).split())
    if not typed:
        return popularity
    covered = 0.0
    for index, word in enumerate(typed):
        pairs = {a + b for a, b in zip(typed[max(0, index - 1):index + 2], typed[index:index + 2])}  # 'de marco' = 'DeMarco'
        weight = 0.25 if word in SMALL_WORDS else 1
        if word in strong or pairs & strong:
            covered += weight
        elif index == len(typed) - 1 and any(name_word.startswith(word) for name_word in strong):
            covered += weight * 0.9  # still being typed
        elif len(word) > 4 and any(SequenceMatcher(None, word, name_word).ratio() > 0.85 for name_word in strong):
            covered += weight * 0.95  # a typing mistake, or 'believin' for 'believing'
        elif word in extra:
            covered += weight / 2
    total = sum(0.25 if word in SMALL_WORDS else 1 for word in typed)
    plain = fold(REMASTER.sub(" ", plain_title(name))).split()
    unasked = [word for word in plain if word not in typed and word not in SMALL_WORDS and not word.startswith(typed[-1])]
    points = 5 * covered / total + 3 * popularity - min(1.0, 0.2 * len(unasked))
    if set(unasked) & (OTHER_VERSIONS | {"reverb", "ending", "piano", "lullaby", "originally"}):
        points -= 1.5
    return points


# Uploads that contain the song, but are something else.
NOT_THE_SONG = {"reaction", "reacts", "tutorial", "lesson", "loop", "hour", "hours", "teaser", "trailer", "boosted", "parody",
                "backing", "drumless", "orchestral", "8bit", "lofi", "rehearsal", "session", "konzert", "concert", "unplugged"}


def score_recording(track: dict, entry: dict):
    """Points for a page of YouTube or SoundCloud, or None if it is not the wanted recording."""
    name, channel = words(entry.get("title") or ""), entry.get("channel") or entry.get("uploader") or ""
    title, short = words(plain_title(track["title"])), words(plain_title(track["short"]))
    length, duration = entry.get("duration") or 0, track.get("duration") or 0
    if not title or not length:
        return None
    if not title <= name and not (short and short <= name and (title - name).isdisjoint(OTHER_VERSIONS)):
        return None
    # The length is the best proof. Videos with an introduction and shortened versions differ in it.
    difference = abs(length - duration)
    if duration and difference > max(3, duration * 0.015):
        return None
    artists = [artist for artist in (words(artist) for artist in [track["artist"], *track.get("artists", [])]) if artist]
    squeezed = {"".join(fold(artist).split()) for artist in [track["artist"], *track.get("artists", [])]}
    official = words(channel) - {"topic", "official", "vevo", "music"} in artists or \
        re.sub(r"(vevo|official|music|topic)$", "", "".join(fold(channel).split())) in squeezed
    if not official and not any(artist <= name | words(channel) for artist in artists):
        return None
    wanted = words(track["title"]) | words(track.get("album", "")) | set().union(*artists)
    if (name - wanted) & (OTHER_VERSIONS | NOT_THE_SONG):
        return None
    points = 40.0 - 6 * difference + (30 if official else 0)
    points += 8 if "audio" in name or channel.endswith(" - Topic") else 0
    points -= 6 if "video" in name else 0
    return points - min(10, len(name - wanted - {"official", "audio", "video", "lyrics", "lyric", "hd", "hq"}))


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
