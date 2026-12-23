#!/usr/bin/env python3
"""Install yt-dlp from a checked archive, or without arguments the newest release. YouTube changes often, so an old
version stops working after some weeks. Runs as root."""
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import urllib.request
import zipfile

RELEASE = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
FILES = {"x86_64": "yt-dlp_linux", "aarch64": "yt-dlp_linux_aarch64", "armv7l": "yt-dlp_linux_armv7l", "armv8l": "yt-dlp_linux_armv7l"}


def install(archive: str, version: str, app: str):
    new, target, old = (os.path.join(app, name) for name in ("yt-dlp.new", "yt-dlp", "yt-dlp.old"))
    for path in (new, old):
        shutil.rmtree(path, ignore_errors=True)
    with zipfile.ZipFile(archive) as files:
        files.extractall(new)
    for base, _, names in os.walk(new):
        os.chmod(base, 0o755)
        for name in names:
            os.chmod(os.path.join(base, name), 0o644)
    program = next(name for name in os.listdir(new) if name.startswith("yt-dlp_linux"))
    os.chmod(os.path.join(new, program), 0o755)
    os.symlink(program, os.path.join(new, "yt-dlp"))
    if os.path.exists(target):
        os.rename(target, old)
    os.rename(new, target)
    shutil.rmtree(old, ignore_errors=True)
    os.makedirs(os.path.join(app, "versions"), exist_ok=True)
    with open(os.path.join(app, "versions", "yt-dlp"), "w", encoding="utf-8") as handle:
        handle.write(version + "\n")


def newest(app: str):
    with urllib.request.urlopen(RELEASE, timeout=30) as response:
        release = json.load(response)
    version = release["tag_name"]
    try:
        with open(os.path.join(app, "versions", "yt-dlp"), encoding="utf-8") as handle:
            if handle.read().strip() == version:
                print(f"yt-dlp {version} is the newest version")
                return
    except FileNotFoundError:
        pass
    name = FILES[platform.machine()] + ".zip"
    asset = next(asset for asset in release["assets"] if asset["name"] == name)
    with tempfile.NamedTemporaryFile() as archive, urllib.request.urlopen(asset["browser_download_url"], timeout=60) as response:
        shutil.copyfileobj(response, archive)
        archive.flush()
        with open(archive.name, "rb") as handle:
            if "sha256:" + hashlib.sha256(handle.read()).hexdigest() != asset["digest"]:
                sys.exit("the checksum of yt-dlp is wrong, so it was not installed")
        install(archive.name, version, app)
    print(f"yt-dlp was updated to {version}")


if __name__ == "__main__":
    if len(sys.argv) == 4:
        install(*sys.argv[1:])
    else:
        newest(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
