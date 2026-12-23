#!/usr/bin/env python3
"""End-to-end test: search, play, star and collect songs through a real Navidrome and two real slskd programs.

Everything runs on this machine without root rights or accounts. A tiny Soulseek server and a tiny catalog stand in
for the internet, and the music consists of generated noise.

    NAVIDROME=/path/navidrome SLSKD=/path/slskd python3 tests/e2e.py [play|wishes|limits|web]

The parts are independent of each other. Without a name all of them run at the same time.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fake_soulseek

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "app")
NAVIDROME, SLSKD = os.environ["NAVIDROME"], os.environ["SLSKD"]
PARTS = ("play", "wishes", "limits", "web")
PART = sys.argv[1] if len(sys.argv) > 1 else ""
BASE = tempfile.mkdtemp(prefix=f"songwell-{PART}-") if PART else ""
FIRST_PORT = 24500 + 20 * (PARTS.index(PART) if PART else 0)
ND, SW, SLSK, SHARER, CATALOG, SOULSEEK, SHARER_PEER, SLSK_PEER = range(FIRST_PORT, FIRST_PORT + 8)
KEY = "test-key-test-key-test-key"
ARTIST, ALBUM = {"id": 7, "name": "Song & Well Orchestra"}, {"id": 70, "title": "Test Signals: Vol. 1"}
TITLES = {701: "First Tone", 702: "Second Tone (feat. Noise)", 703: "Third Tone", 704: "Nobody Has This"}
SECONDS = 40
processes: list = []


# --- Stand-ins ------------------------------------------------------------------

def catalog_track(number: int) -> dict:
    return {"id": number, "title": TITLES[number], "title_short": TITLES[number].split(" (")[0], "duration": SECONDS,
            "rank": 800_000 if number == 701 else 1000, "track_position": number - 700, "disk_number": 1, "isrc": f"TEST{number}", "artist": ARTIST, "album": ALBUM,
            "release_date": "2020-02-02", "contributors": [ARTIST]}


class Catalog(BaseHTTPRequestHandler):
    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        path, query = parts.path.strip("/"), dict(urllib.parse.parse_qsl(parts.query))
        album = {**ALBUM, "artist": ARTIST, "nb_tracks": len(TITLES), "duration": 160, "release_date": "2020-02-02",
                 "record_type": "album", "genres": {"data": [{"name": "Noise"}]}}
        tracks = [catalog_track(number) for number in TITLES]
        answers = {"album/70": album, "album/70/tracks": {"data": tracks}, "artist/7": {**ARTIST, "nb_album": 1},
                   "artist/7/albums": {"data": [album]}, "artist/7/top": {"data": tracks},
                   **{f"track/{number}": catalog_track(number) for number in TITLES}}
        kind, body = "application/json", None
        if path.startswith("search"):
            hit = any(word in query["q"].lower() for word in ("tone", "signals", "orchestra"))
            data = {"search": tracks, "search/album": [album], "search/artist": [{**ARTIST, "nb_album": 1}]}[path]
            body = {"data": data if hit else []}
        elif path.endswith("/image"):
            with open(os.path.join(BASE, "cover.jpg"), "rb") as handle:
                kind, body = "image/jpeg", handle.read()
        elif path == "api/get":
            body = {"syncedLyrics": "[00:01.00] La la la"} if query["track_name"] == "First Tone" else {}
        else:
            body = answers.get(path, {"error": {"code": 800, "message": "no data"}})
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def make_music():
    folder = os.path.join(BASE, "shared", "Song & Well Orchestra", "Test Signals Vol 1 [FLAC]")
    os.makedirs(folder)

    def noise(name, seconds=SECONDS, *options):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=d={seconds}:c=pink:r=44100:a=0.4", "-ac", "2",
                        "-metadata", "title=wrong", "-metadata", "musicbrainz_albumid=broken", *options,
                        os.path.join(folder, name)], check=True)
    noise("01 - First Tone.flac")
    noise("01 - First Tone (Live).flac")
    noise("02. second tone.mp3", SECONDS, "-b:a", "320k")
    noise("03 Third Tone.flac", 12)      # an incomplete rip that must be refused
    noise("03 Third Tone.mp3", SECONDS, "-b:a", "192k")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=teal:s=300x300", "-frames:v", "1",
                    os.path.join(BASE, "cover.jpg")], check=True)


def start(name: str, command: list, **env):
    log = open(os.path.join(BASE, name + ".log"), "wb")  # pylint: disable=consider-using-with
    process = subprocess.Popen(command, stdout=log, stderr=log, cwd=BASE, env={**os.environ, **env}, start_new_session=True)
    processes.append(process)
    return process


def wait(what: str, check, seconds: float = 60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except OSError:
            pass
        time.sleep(0.3)
    raise AssertionError(f"timeout: {what}")


# --- Client -----------------------------------------------------------------------

APP_KEY = "nds_" + "e2eTestKey" + "0" * 12  # only valid in this test
LOGIN = {"u": "admin", "p": "test-password", "v": "1.16.1", "c": "e2e"}


def http_get(url, data=None, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, data, headers or {}), timeout=100) as response:
        return response.read(), response.headers


def address(endpoint, port=SW, **query):
    return f"http://127.0.0.1:{port}/rest/{endpoint}?" + urllib.parse.urlencode({**LOGIN, "f": "json", **query}, doseq=True)


def rest(endpoint, port=SW, **query):
    reply = json.loads(http_get(address(endpoint, port, **query))[0])["subsonic-response"]
    assert reply["status"] == "ok", (endpoint, reply)
    return reply


def well(path, body=None, cookie=""):
    data = json.dumps(body).encode() if body is not None else None
    raw, headers = http_get(f"http://127.0.0.1:{SW}/well/api/{path}", data, {"Content-Type": "application/json", "Cookie": cookie})
    return json.loads(raw), headers


def duration(data: bytes) -> float:
    path = os.path.join(BASE, "played")
    with open(path, "wb") as handle:
        handle.write(data)
    result = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-progress", "-", "-"], capture_output=True, check=True)
    times = [line for line in result.stdout.decode().splitlines() if line.startswith("out_time_us=")]
    return int(times[-1].split("=")[1]) / 1e6


def step(text):
    print("•", text, flush=True)


# --- Test --------------------------------------------------------------------------

def setup():
    make_music()
    for name in ("music", "incoming/incomplete", "incoming/downloads", "state", "slskd", "sharer", "nd"):
        os.makedirs(os.path.join(BASE, name))
    network = fake_soulseek.start(SOULSEEK)
    server = ThreadingHTTPServer(("127.0.0.1", CATALOG), Catalog)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    soulseek = {"SLSKD_SLSK_ADDRESS": "127.0.0.1", "SLSKD_SLSK_PORT": str(SOULSEEK)}
    with open(os.path.join(BASE, "sharer.yml"), "w", encoding="utf-8") as handle:
        json.dump({"shares": {"directories": [os.path.join(BASE, "shared")]}, "soulseek": {"username": "sharer", "password": "x", "listen_port": SHARER_PEER},
                   "web": {"port": SHARER, "ip_address": "127.0.0.1", "https": {"disabled": True}, "authentication": {"disabled": True}},
                   "transfers": {"upload": {"speed_limit": 700}}}, handle)
    start("sharer", [SLSKD], SLSKD_APP_DIR=os.path.join(BASE, "sharer"), SLSKD_CONFIG=os.path.join(BASE, "sharer.yml"), **soulseek)

    env = {"MUSIC_DIR": BASE + "/music", "INCOMING_DIR": BASE + "/incoming", "STATE_DIR": BASE + "/state",
           "SLSKD_CONFIG": BASE + "/state/slskd.yml", "SLSKD_API_KEY": KEY, "SLSKD_URL": f"http://127.0.0.1:{SLSK}",
           "SOULSEEK_PORT": str(SLSK_PEER), "NAVIDROME_URL": f"http://127.0.0.1:{ND}", "NAVIDROME_USER": "songwell",
           "NAVIDROME_PASSWORD": "service-password", "CATALOG_URL": f"http://127.0.0.1:{CATALOG}",
           "LYRICS_URL": f"http://127.0.0.1:{CATALOG}", "PORT": str(SW),
           "YTDLP": os.path.join(HERE, "fake_ytdlp.py") if PART in ("web", "limits") else "/nonexistent",
           "FAKE_YTDLP_DIR": BASE, "KEEP_SECONDS": "10"}
    subprocess.run([sys.executable, APP + "/songwell.py", "soulseek"], check=True, env={**os.environ, **env})
    start("slskd", [SLSKD], SLSKD_APP_DIR=BASE + "/slskd", SLSKD_CONFIG=env["SLSKD_CONFIG"], **soulseek)
    start("navidrome", [NAVIDROME], ND_MUSICFOLDER=env["MUSIC_DIR"], ND_DATAFOLDER=BASE + "/nd", ND_ADDRESS="127.0.0.1",
          ND_PORT=str(ND), ND_ENABLEINSIGHTSCOLLECTOR="false", ND_ENABLEEXTERNALSERVICES="false")
    wait("Navidrome", lambda: http_get(f"http://127.0.0.1:{ND}/ping"))
    json_type = {"Content-Type": "application/json"}
    admin = json.loads(http_get(f"http://127.0.0.1:{ND}/auth/createAdmin", json.dumps({"username": LOGIN["u"], "password": LOGIN["p"]}).encode(), json_type)[0])
    for user in ({"userName": "songwell", "name": "Songwell", "password": "service-password", "isAdmin": True},
                 {"userName": "guest", "name": "Guest", "password": "guest-password", "isAdmin": False}):
        http_get(f"http://127.0.0.1:{ND}/api/user", json.dumps(user).encode(), {**json_type, "X-ND-Authorization": "Bearer " + admin["token"]})
    start("songwell", [sys.executable, APP + "/songwell.py"], **env)
    wait("Songwell", lambda: http_get(f"http://127.0.0.1:{SW}/health"))
    wait("sharer", lambda: "sharer" in network.logins)

    step("sign in to the web interface and set the Soulseek login there")
    try:
        well("status")
        raise AssertionError("no login needed")
    except urllib.error.HTTPError as exc:
        assert exc.code == 401
    cookie = well("login", {"username": LOGIN["u"], "password": LOGIN["p"]})[1]["Set-Cookie"].split(";")[0]
    wait("slskd", lambda: http_get(f"http://127.0.0.1:{SLSK}/health"))
    assert well("status", cookie=cookie)[0]["soulseek"]["configured"] is False
    well("soulseek", {"username": "listener", "password": "secret", "share": False}, cookie)
    wait("Soulseek login", lambda: well("status", cookie=cookie)[0]["soulseek"]["connected"])
    wait("shared files", lambda: json.loads(http_get(f"http://127.0.0.1:{SHARER}/api/v0/application")[0])["shares"]["files"] >= 5)
    http_get(f"http://127.0.0.1:{ND}/api/player", json.dumps({"name": "phone", "apiKey": APP_KEY}).encode(),
             {**json_type, "X-ND-Authorization": "Bearer " + admin["token"]})
    return network, cookie


def with_key(endpoint, **query):
    """Ask like an app that was set up with an API key instead of a password."""
    query = urllib.parse.urlencode({"apiKey": APP_KEY, "v": "1.16.1", "c": "e2e", "f": "json", **query})
    reply = json.loads(http_get(f"http://127.0.0.1:{SW}/rest/{endpoint}?{query}")[0])["subsonic-response"]
    assert reply["status"] == "ok", reply
    return reply


def play(cookie):
    step("search in the app finds songs that are not in the library")
    found = rest("search3", query="first tone")["searchResult3"]
    assert [song["title"] for song in found["song"]] == list(TITLES.values()), found
    assert found["album"][0]["id"] == "sw-al-70" and found["artist"][0]["id"] == "sw-ar-7"
    assert not rest("search3", query='""')["searchResult3"].get("song"), "an empty search must only list the library"
    raw = http_get(address("search3", query="tone", f="xml"))[0].decode()
    assert 'id="sw-t-701"' in raw and raw.startswith("<?xml")
    album = rest("getAlbum", id="sw-al-70")["album"]
    assert len(album["song"]) == 4 and album["song"][0]["track"] == 1

    step("an app with an API key can search and open an album")
    assert with_key("search3", query="first tone")["searchResult3"]["song"][0]["id"] == "sw-t-701"
    assert len(with_key("getAlbum", id="sw-al-70")["album"]["song"]) == 4
    assert with_key("getSong", id="sw-t-701")["song"]["albumId"] == "sw-al-70"
    with_key("getAlbumInfo2", id="sw-al-70")
    assert with_key("getArtist", id="sw-ar-7")["artist"]["album"]

    step("wrong passwords get nothing")
    for query in ({"p": "wrong"}, {"u": "nobody"}):
        reply = json.loads(http_get(address("stream", id="sw-t-701", **query))[0])["subsonic-response"]
        assert reply["error"]["code"] == 40, reply

    step("play a song that is not there: it starts before the download is finished")
    started = time.monotonic()
    connection = http.client.HTTPConnection("127.0.0.1", SW, timeout=100)
    connection.request("GET", address("stream", id="sw-t-701").split(str(SW), 1)[1])
    response = connection.getresponse()
    assert response.status == 200 and response.getheader("Content-Type") == "audio/flac", (response.status, response.headers, response.read(300))
    data = response.read(50_000)
    first = time.monotonic() - started
    job = next(job for job in well("status", cookie=cookie)[0]["jobs"] if job["id"] == "701")
    data += response.read()
    total = time.monotonic() - started
    print(f"  first sound after {first:.1f}s, whole file after {total:.1f}s")
    assert job["state"] == "downloading", job
    assert len(data) == int(response.getheader("Content-Length")) and abs(duration(data) - SECONDS) < 1

    step("the song is in the library with clean tags, cover and lyrics")
    song = wait("import", lambda: rest("search3", ND, query="first tone")["searchResult3"].get("song"))[0]
    assert (song["title"], song["album"], song["track"], song["year"], song["suffix"]) == ("First Tone", ALBUM["title"], 1, 2020, "flac"), song
    folder = os.path.join(BASE, "music", ARTIST["name"], "Test Signals_ Vol. 1 (2020)")
    assert sorted(os.listdir(folder)) == ["01 First Tone.flac", "01 First Tone.lrc", "cover.jpg"], os.listdir(folder)
    wait("job end", lambda: rest("getSong", id="sw-t-701")["song"]["id"] == song["id"])
    again, headers = http_get(address("stream", id="sw-t-701"))
    assert headers["Content-Type"] == "audio/flac" and abs(duration(again) - SECONDS) < 1
    ids = [entry["id"] for entry in rest("search3", query="first tone")["searchResult3"]["song"]]
    assert song["id"] in ids and "sw-t-701" not in ids, "a song must not be listed twice"

    step("catalog entries have every field that Navidrome sends, with the same type")
    real = rest("getAlbum", ND, id=song["albumId"])["album"]
    for ours, theirs in ((album, real), (album["song"][0], real["song"][0]),
                         (found["artist"][0], rest("search3", ND, query=ARTIST["name"])["searchResult3"]["artist"][0])):
        different = {key: value for key, value in theirs.items() if key not in ("playCount", "played", "artistImageUrl")  # all optional
                     and type(ours.get(key)) is not type(value)}
        assert not different, different

    step("the unfinished album shows its missing songs")
    songs = rest("getAlbum", id=song["albumId"])["album"]["song"]
    assert [entry["id"] for entry in songs] == [song["id"], "sw-t-702", "sw-t-703", "sw-t-704"], songs
    raw = http_get(address("getAlbum", id=song["albumId"], f="xml"))[0].decode()
    assert raw.index("First Tone") < raw.index("Second Tone") < raw.index("Third Tone")


def wishes(cookie):
    step("add a song in the web interface")
    well("add", {"song": "701"}, cookie)
    song = wait("import", lambda: rest("search3", ND, query="first tone")["searchResult3"].get("song"))[0]

    step("a client with little bandwidth gets a small stream while the download runs")
    data, headers = http_get(address("stream", id="sw-t-702", maxBitRate=64, format="opus"))
    assert headers["Content-Type"] == "audio/ogg" and abs(duration(data) - SECONDS) < 1
    assert len(data) < SECONDS * 64_000 / 8 * 1.3, len(data)

    step("star and playlist: the download comes first, then the wish is carried out")
    playlist = rest("createPlaylist", name="Mix", songId=[song["id"], "sw-t-703"])["playlist"]["id"]
    rest("star", id="sw-t-703")
    entries = wait("playlist", lambda: rest("getPlaylist", id=playlist)["playlist"].get("entry"), 120)
    assert [entry["title"] for entry in entries] == ["First Tone", "Third Tone"], entries
    assert entries[1]["suffix"] == "mp3", "the broken FLAC must not be used"
    wait("star", lambda: [entry["title"] for entry in rest("getStarred2")["starred2"].get("song", [])] == ["Third Tone"])


def limits(cookie):
    step("a song that nobody shares fails with a clear message, if only Soulseek is allowed")
    well("settings", {"source": "soulseek"}, cookie)
    well("add", {"song": "704"}, cookie)
    job = wait("failure", lambda: next((j for j in well("status", cookie=cookie)[0]["jobs"] if j["id"] == "704" and j["state"] == "failed"), None), 120)
    assert "nobody shares" in job["error"], job

    step("downloads can be limited to administrators")
    well("settings", {"who": "admins"}, cookie)
    reply = json.loads(http_get(address("star", id="sw-t-704", u="guest", p="guest-password"))[0])["subsonic-response"]
    assert reply["status"] == "failed" and "administrators" in reply["error"]["message"], reply


def finished(cookie, song):
    job = wait("job " + song, lambda: next((j for j in well("status", cookie=cookie)[0]["jobs"] if j["id"] == song and j["state"] in ("done", "failed")), None), 120)
    assert job["state"] == "done", job
    return job


def web(cookie):
    step("a song that is not on Soulseek comes from YouTube")
    well("add", {"song": "704"}, cookie)
    assert finished(cookie, "704")["from"] == "YouTube"
    song = rest("search3", ND, query="nobody has")["searchResult3"]["song"][0]
    assert (song["title"], song["album"], song["suffix"], song["duration"]) == ("Nobody Has This", ALBUM["title"], "m4a", SECONDS), song

    step("play at once from YouTube, and keep the lossless file from Soulseek")
    well("settings", {"source": "instant"}, cookie)
    started = time.monotonic()
    data, headers = http_get(address("stream", id="sw-t-701"))
    print(f"  whole song after {time.monotonic() - started:.1f}s")
    assert headers["Content-Type"] == "audio/mp4" and abs(duration(data) - SECONDS) < 1, headers
    assert finished(cookie, "701")["from"] == "sharer"
    song = rest("search3", ND, query="first tone")["searchResult3"]["song"][0]
    assert song["suffix"] == "flac", song

    step("an app that reads in pieces gets the rest of the same file, everybody else gets the new one")
    rest_of_it, headers = http_get(address("stream", id="sw-t-701"), headers={"Range": "bytes=5000-"})
    assert headers["Content-Type"] == "audio/mp4" and rest_of_it == data[5000:]
    for query, extra in (({}, {}), ({"c": "other"}, {"Range": "bytes=0-"})):
        assert http_get(address("stream", id="sw-t-701", **query), headers=extra)[1]["Content-Type"] == "audio/flac"

    step("if YouTube refuses, SoundCloud is used")
    open(os.path.join(BASE, "refuse"), "w", encoding="utf-8").close()
    well("settings", {"source": "youtube"}, cookie)
    well("add", {"song": "702"}, cookie)
    assert finished(cookie, "702")["from"] == "SoundCloud"
    assert well("status", cookie=cookie)[0]["youtube"] == {"ready": True, "refused": True}

    step("the switch for sharing works without entering the password again")
    def shared():
        return json.loads(http_get(f"http://127.0.0.1:{SLSK}/api/v0/application", headers={"X-API-Key": KEY})[0])["shares"]["files"]
    assert shared() == 0
    well("soulseek", {"username": "listener", "password": "", "share": True}, cookie)
    wait("sharing", lambda: shared() == 3)
    well("soulseek", {"username": "listener", "password": "", "share": False}, cookie)
    wait("no sharing", lambda: shared() == 0)
    assert well("status", cookie=cookie)[0]["soulseek"]["connected"]


def main():
    network, cookie = setup()
    {"play": play, "wishes": wishes, "limits": limits, "web": web}[PART](cookie)
    step("nothing is left behind")
    wait("clean up", lambda: not os.listdir(os.path.join(BASE, "incoming", "downloads")))
    assert len(network.searches) < 8, network.searches


def run_all():
    """Run the parts side by side and show their output one after another."""
    begin = time.monotonic()
    # pylint: disable=consider-using-with
    running = {part: subprocess.Popen([sys.executable, __file__, part], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for part in PARTS}
    outputs: dict = {}
    readers = [threading.Thread(target=lambda part=part, child=child: outputs.update({part: child.communicate()[0]}))
               for part, child in running.items()]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    for part, child in running.items():
        print(f"== {part}: {'failed' if child.returncode else 'passed'}\n{outputs[part].decode()}")
    print(f"{time.monotonic() - begin:.0f} seconds")
    sys.exit(any(child.returncode for child in running.values()))


if __name__ == "__main__":
    if not PART:
        run_all()
    success = False
    try:
        main()
        success = True
    finally:
        for running in processes:
            os.killpg(running.pid, signal.SIGTERM)
        for running in processes:
            running.wait(20)
        if success and not os.environ.get("KEEP"):
            shutil.rmtree(BASE, ignore_errors=True)
        else:
            for log_name in ("songwell", "slskd", "sharer", "navidrome"):
                try:
                    with open(os.path.join(BASE, log_name + ".log"), encoding="utf-8", errors="replace") as log_file:
                        print(f"\n--- {log_name} ---\n" + "".join(log_file.readlines()[-30:]))
                except FileNotFoundError:
                    pass
            print("Files:", BASE)
