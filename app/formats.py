"""Catalog entries in the format of the Subsonic API, as JSON or XML."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from matching import FORMATS

NAMESPACE = "http://subsonic.org/restapi"
ET.register_namespace("", NAMESPACE)

SONG, ALBUM, ARTIST = "sw-t-", "sw-al-", "sw-ar-"
PREFIX = "sw-"
CREATED = "2000-01-01T00:00:00Z"  # demanded by the API, unknown for songs that are not in the library

# Navidrome always sends these OpenSubsonic fields in JSON, even without a value, and some apps insist on them.
SONG_FIELDS = {
    "bpm": 0, "comment": "", "sortName": "", "mediaType": "song", "musicBrainzId": "", "isrc": [], "genres": [], "replayGain": {},
    "channelCount": 0, "samplingRate": 0, "bitDepth": 0, "moods": [], "artists": [], "displayArtist": "", "albumArtists": [],
    "displayAlbumArtist": "", "contributors": [], "displayComposer": "", "explicitStatus": "", "groupings": [], "works": [],
    "movements": [],
}
ALBUM_FIELDS = {
    "userRating": 0, "genres": [], "musicBrainzId": "", "isCompilation": False, "sortName": "", "discTitles": [],
    "originalReleaseDate": {}, "releaseDate": {}, "releaseTypes": [], "recordLabels": [], "moods": [], "artists": [],
    "displayArtist": "", "explicitStatus": "", "version": "",
}
ARTIST_FIELDS = {"musicBrainzId": "", "sortName": "", "roles": []}
OPTIONAL = {*SONG_FIELDS, *ALBUM_FIELDS, *ARTIST_FIELDS}  # left out of XML when empty, like Navidrome does


def created(date: str) -> str:
    return date + "T00:00:00Z" if len(date) == 10 and year(date) else CREATED


def genres(name: str) -> list:
    return [{"name": name}] if name else []


def year(date: str) -> int:
    return int(date[:4]) if date[:4].isdigit() else 0


def compact(values: dict) -> dict:
    return {key: value for key, value in values.items() if value not in ("", None, 0) or key in ("id", "isDir")}


def song(track: dict, kind: str) -> dict:
    """A song that is not in the library yet; `kind` is the format it will probably have."""
    rate = {"flac": 900, "mp3": 320}.get(kind, 130)
    album_id = ALBUM + track["album_id"] if track["album_id"] else ""
    entry = compact({
        "id": SONG + track["id"], "parent": album_id, "isDir": False, "title": track["title"], "album": track["album"],
        "artist": track["artist"], "track": track["track"], "discNumber": track["disc"], "year": year(track["date"]),
        "genre": track.get("genre"), "coverArt": album_id, "duration": track["duration"], "bitRate": rate,
        "size": track["duration"] * rate * 125, "suffix": kind, "contentType": FORMATS[kind],
        "albumId": album_id, "artistId": ARTIST + track["artist_id"], "type": "music", "mediaType": "song",
        "displayArtist": " • ".join(track["artists"]), "displayAlbumArtist": track.get("album_artist"),
        "explicitStatus": "explicit" if track["explicit"] else "", "created": created(track["date"]),
        "path": "/".join(part.replace("/", "_") for part in (track["artist"], track["album"], f"{track['title']}.{kind}")),
    })
    artists = [{"id": ARTIST + track["artist_id"], "name": track["artist"]}]
    entry.update(isVideo=False, artists=artists, genres=genres(track.get("genre")), sortName=track["title"].lower(),
                 isrc=[track["isrc"]] if track["isrc"] else [],
                 albumArtists=artists if track.get("album_artist") == track["artist"] else [])
    return {**SONG_FIELDS, **entry}


def album(item: dict) -> dict:
    entry = compact({
        "id": ALBUM + item["id"], "name": item["title"], "artist": item["artist"], "coverArt": ALBUM + item["id"],
        "artistId": ARTIST + item["artist_id"] if item["artist_id"] else "", "year": year(item["date"]),
        "genre": item["genre"], "created": created(item["date"]),
        "displayArtist": item["artist"], "explicitStatus": "explicit" if item["explicit"] else "",
    })
    entry.update(songCount=item["tracks"], duration=item["duration"], genres=genres(item["genre"]), sortName=item["title"].lower())
    if created(item["date"]) != CREATED:
        entry["releaseDate"] = dict(zip(("year", "month", "day"), map(int, item["date"].split("-"))))
    if item["artist_id"]:
        entry["artists"] = [{"id": ARTIST + item["artist_id"], "name": item["artist"]}]
    kind = {"single": "Single", "ep": "EP", "album": "Album"}.get(item["type"])
    if kind:
        entry["releaseTypes"] = [kind]
    return {**ALBUM_FIELDS, **entry}


def album_child(item: dict) -> dict:
    """An album as a folder, for clients that browse folders (search2, getMusicDirectory)."""
    entry = compact({
        "id": ALBUM + item["id"], "parent": ARTIST + item["artist_id"] if item["artist_id"] else "", "isDir": True,
        "title": item["title"], "name": item["title"], "album": item["title"], "artist": item["artist"],
        "year": year(item["date"]), "coverArt": ALBUM + item["id"], "duration": item["duration"], "songCount": item["tracks"],
        "mediaType": "album", "sortName": item["title"].lower(), "displayArtist": item["artist"],
    })
    return {**SONG_FIELDS, **entry}


def artist(item: dict) -> dict:
    return {**ARTIST_FIELDS, "id": ARTIST + item["id"], "name": item["name"], "coverArt": ARTIST + item["id"],
            "albumCount": item["albums"], "sortName": item["name"].lower(), "roles": ["albumartist", "artist"]}


# --- XML ----------------------------------------------------------------------

def element(name: str, value) -> str:
    """Turn our own entries into XML: plain values become attributes, lists and objects become children."""
    if not isinstance(value, dict):
        return f"<{name}>{escape(_text(value))}</{name}>"
    attributes, children = "", ""
    for key, item in value.items():
        if key in OPTIONAL and not item:
            continue
        if isinstance(item, list):
            children += "".join(element(key, part) for part in item)
        elif isinstance(item, dict):
            children += element(key, item)
        else:
            attributes += f" {key}={quoteattr(_text(item))}"
    return f"<{name}{attributes}>{children}</{name}>" if children else f"<{name}{attributes}/>"


def _text(value) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def render(body: dict, form: str, callback: str = "", server_version: str = "") -> tuple:
    """A complete answer: (content type, bytes)."""
    inner = {"status": "ok", "version": "1.16.1", "type": "navidrome", "serverVersion": server_version or "songwell",
             "openSubsonic": True, **body}
    if form in ("json", "jsonp"):
        text = json.dumps({"subsonic-response": inner}, ensure_ascii=False)
        if form == "jsonp" and callback:
            return "application/javascript", f"{callback}({text})".encode()
        return "application/json", text.encode()
    return "application/xml", ('<?xml version="1.0" encoding="UTF-8"?>\n'
                               + element("subsonic-response", {"xmlns": NAMESPACE, **inner})).encode()


class Answer:
    """An answer of Navidrome, in JSON or XML, to which entries can be added."""

    def __init__(self, raw: bytes, form: str):
        self.json = form in ("json", "jsonp")
        if self.json:
            text = raw.decode("utf-8")
            start, end = text.index("{"), text.rindex("}") + 1
            self.before, self.after = text[:start], text[end:]
            self.root = json.loads(text[start:end])
            self.ok = self.root["subsonic-response"].get("status") == "ok"
        else:
            self.root = ET.fromstring(raw)
            self.ok = self.root.get("status") == "ok"

    def _section(self, name: str):
        if self.json:
            return self.root["subsonic-response"].setdefault(name, {})
        found = self.root.find(f"{{{NAMESPACE}}}{name}")
        return found if found is not None else ET.SubElement(self.root, f"{{{NAMESPACE}}}{name}")

    def value(self, section: str, name: str) -> str:
        part = self._section(section)
        return str(part.get(name) or "")

    def items(self, section: str, name: str) -> list:
        """The entries as dictionaries with their plain values."""
        part = self._section(section)
        if self.json:
            return part.get(name) or []
        return [dict(item.attrib) for item in part.findall(f"{{{NAMESPACE}}}{name}")]

    def extend(self, section: str, name: str, entries: list):
        part = self._section(section)
        if self.json:
            if entries:
                part[name] = (part.get(name) or []) + entries
            return
        for entry in entries:
            part.append(ET.fromstring(element(name, {"xmlns": NAMESPACE, **entry})))

    def sort_songs(self, section: str):
        """Put the songs of an album into their order after adding to it."""
        part = self._section(section)

        def place(item):
            return int(item.get("discNumber") or 1), int(item.get("track") or 0)

        if self.json:
            part["song"] = sorted(part.get("song") or [], key=place)
        else:
            songs = part.findall(f"{{{NAMESPACE}}}song")
            for item in songs:
                part.remove(item)
            part.extend(sorted(songs, key=place))

    def set(self, section: str, **values):
        part = self._section(section)
        for key, value in values.items():
            if self.json:
                part[key] = value
            else:
                part.set(key, _text(value))

    def data(self) -> bytes:
        if self.json:
            return (self.before + json.dumps(self.root, ensure_ascii=False) + self.after).encode()
        return ET.tostring(self.root, encoding="utf-8", xml_declaration=True)
