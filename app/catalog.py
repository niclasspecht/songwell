"""The online catalog: titles, albums, artists and artwork from Deezer's public API.

Only search words and catalog numbers are sent. No account or key is needed, and no audio comes from here.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import matching
from common import CATALOG_URL, Cache, Rejected, Unavailable, fetch, fold

cache = Cache(3600)
pool = ThreadPoolExecutor(12, thread_name_prefix="catalog")


def get(path: str, **query):
    url = f"{CATALOG_URL}/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
    known = cache.get(url)
    if known is not None:
        return known
    for pause in (0.7, 1.5, 3, 0):
        try:
            data = json.loads(fetch(url, timeout=6)[0])
        except (OSError, ValueError) as exc:
            raise Unavailable(f"catalog: {exc}") from exc
        if not (pause and isinstance(data, dict) and (data.get("error") or {}).get("code") == 4):
            break
        time.sleep(pause)  # more than 50 requests in five seconds
    if isinstance(data, dict) and data.get("error"):
        error = data["error"]
        if error.get("code") == 800:
            raise Rejected("not in the catalog")
        raise Unavailable(f"catalog: {error.get('message')}")
    return cache.put(url, data)


def number(value) -> str:
    if not re.fullmatch(r"[0-9]{1,18}", str(value)):
        raise Rejected("not a catalog number")
    return str(value)


def _track(raw: dict, album: dict = None) -> dict:
    album = album or raw.get("album") or {}
    artists = [a["name"] for a in raw.get("contributors") or [] if a.get("name")] or [raw["artist"]["name"]]
    return {
        "id": str(raw["id"]), "title": raw["title"], "short": raw.get("title_short") or raw["title"],
        "artist": raw["artist"]["name"], "artist_id": str(raw["artist"]["id"]), "artists": list(dict.fromkeys(artists)),
        "album": album.get("title", ""), "album_id": str(album.get("id", "")),
        "duration": raw.get("duration", 0), "track": raw.get("track_position", 0), "disc": raw.get("disk_number", 1),
        "date": album.get("release_date") or raw.get("release_date") or "", "isrc": raw.get("isrc", ""),
        "explicit": bool(raw.get("explicit_lyrics")),
    }


def _album(raw: dict, artist: dict = None) -> dict:
    artist = raw.get("artist") or artist or {}
    return {
        "id": str(raw["id"]), "title": raw["title"], "artist": artist.get("name", ""),
        "artist_id": str(artist.get("id", "")), "tracks": raw.get("nb_tracks", 0), "duration": raw.get("duration", 0),
        "date": raw.get("release_date", ""), "type": raw.get("record_type", "album"),
        "genre": next((g["name"] for g in (raw.get("genres") or {}).get("data", [])), ""),
        "explicit": bool(raw.get("explicit_lyrics")),
    }


def _artist(raw: dict) -> dict:
    return {"id": str(raw["id"]), "name": raw["name"], "albums": raw.get("nb_album", 0)}


def search(query: str, artists: int, albums: int, songs: int) -> dict:
    """Search all three kinds at once; a count of 0 skips one.

    The order of the catalog depends on the country and often has unknown covers on top, so the results are sorted here.
    """
    texts = [query, matching.without_small_words(query)]
    if len(query.split()) > 1:
        texts.append('track:"' + query.replace('"', " ") + '"')  # songs with exactly this title
    kinds = [("search/artist", query)] * (artists > 0) + [("search/album", query)] * (albums > 0)
    kinds += [("search", text) for text in dict.fromkeys(texts) if text] if songs > 0 else []
    jobs = {(kind, text): pool.submit(get, kind, q=text, limit=50) for kind, text in kinds}

    def results(kind):
        found: dict = {}
        for (name, _), job in jobs.items():
            if name == kind:
                for item in job.result().get("data", []):
                    found.setdefault(item["id"], item)
        return list(found.values())

    def ordered(items, points):
        """Best first. The catalog knows more than the plain numbers tell, so its first places count a little."""
        ranked = sorted(enumerate(items), key=lambda entry: -points(entry[1]) - 0.6 / (entry[0] + 1))
        return [item for _, item in ranked]

    def song_points(item):
        return matching.relevance(query, item["title"], item["artist"]["name"], item["album"]["title"], (item.get("rank") or 0) / 1e6)

    raw_songs = ordered(results("search"), song_points)
    # An album is as popular as its best known song in these results.
    known: dict = {}
    for item in raw_songs:
        known[item["album"]["id"]] = max(known.get(item["album"]["id"], 0), (item.get("rank") or 0) / 1e6)
    raw_albums = ordered(results("search/album"), lambda item: matching.relevance(
        query, item["title"], item["artist"]["name"], "", known.get(item["id"], 0)))
    raw_artists = ordered([item for item in results("search/artist") if matching.related(query, item["name"])],
                          lambda item: matching.relevance(query, item["name"], "", "", min(1, math.log10((item.get("nb_fan") or 0) + 1) / 7)))
    if raw_songs and song_points(raw_songs[0]) > 6:  # a well-known song that fits: show its album and artist as well
        best = raw_songs[0]
        raw_albums = _first(raw_albums, "album", best["album"]["id"]) if albums > 0 else []
        raw_artists = _first(raw_artists, "artist", best["artist"]["id"]) if artists > 0 else []
    return {"artists": [_artist(item) for item in raw_artists[:max(artists, 0)]],
            "albums": [_album(item) for item in raw_albums[:max(albums, 0)]],
            "songs": _unique([_track(item) for item in raw_songs])[:max(songs, 0)]}


def _first(items: list, kind: str, item_id: int) -> list:
    """Move an entry to the top, or add it there."""
    entry = next((item for item in items if item["id"] == item_id), None)
    try:
        entry = entry or get(f"{kind}/{item_id}")
    except (Rejected, Unavailable):
        return items
    return [entry, *(item for item in items if item["id"] != item_id)]


def _unique(songs: list) -> list:
    """The same recording is often listed on several compilations. Keep the first, which is the best known one."""
    kept: list = []
    lengths: dict = {}
    for song in songs:
        same = lengths.setdefault((fold(song["title"]), fold(song["artist"])), [])
        if not any(abs(song["duration"] - length) <= 3 for length in same):
            same.append(song["duration"])
            kept.append(song)
    return kept


def track(track_id: str) -> dict:
    raw = get(f"track/{number(track_id)}")
    result = _track(raw)
    if result["album_id"]:
        # The album decides about date and artist, so that all of its songs stay together in the library.
        details = album(result["album_id"])
        result.update(date=details["date"], album_artist=details["artist"], genre=details["genre"])
    return result


def album(album_id: str) -> dict:
    return _album(get(f"album/{number(album_id)}"))


def album_tracks(album_id: str) -> list:
    details = album(album_id)
    data = get(f"album/{number(album_id)}/tracks", limit=500).get("data", [])
    parent = {"id": details["id"], "title": details["title"], "release_date": details["date"]}
    tracks = [_track(item, parent) for item in data]
    for item in tracks:
        item.update(album_artist=details["artist"], genre=details["genre"])
    return tracks


def artist(artist_id: str) -> dict:
    return _artist(get(f"artist/{number(artist_id)}"))


def artist_albums(artist_id: str) -> list:
    details = get(f"artist/{number(artist_id)}")
    albums = [_album(item, details) for item in get(f"artist/{number(artist_id)}/albums", limit=100).get("data", [])]
    # The same release is often listed several times (clean, explicit, regional).
    unique: dict = {}
    for item in albums:
        key = fold(item["title"])
        if key not in unique or (item["explicit"] and not unique[key]["explicit"]):
            unique[key] = item
    return list(unique.values())


def artist_top(artist_id: str, count: int = 20) -> list:
    return [_track(item) for item in get(f"artist/{number(artist_id)}/top", limit=min(count, 50)).get("data", [])]


def find_artist(name: str):
    """The catalog entry with exactly this name, or None."""
    wanted = fold(name)
    found = get("search/artist", q=name, limit=5).get("data", [])
    return next((_artist(item) for item in found if wanted and fold(item["name"]) == wanted), None)


def image(kind: str, item_id: str, size: int = 0) -> tuple:
    """Return (bytes, content type) of an album or artist picture."""
    name = "xl" if size == 0 or size > 500 else "big" if size > 250 else "medium"
    try:
        body, headers = fetch(f"{CATALOG_URL}/{kind}/{number(item_id)}/image?size={name}", timeout=10)
    except urllib.error.HTTPError as exc:
        raise Rejected("no picture") from exc
    except OSError as exc:
        raise Unavailable(f"catalog: {exc}") from exc
    content_type = headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        raise Rejected("no picture")
    return body, content_type
