#!/usr/bin/env python3
"""Install yt-dlp from a checked archive, or without arguments the newest release. YouTube changes often, so an old
version stops working after some weeks. Runs as root."""
import hashlib
import os
import platform
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

RELEASES = "https://github.com/yt-dlp/yt-dlp/releases"  # not the API, because that limits requests per address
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


def fetch(address: str):
    return urllib.request.urlopen(f"{RELEASES}/{address}", timeout=60)


def newest(app: str):
    with fetch("latest") as page:  # leads to …/releases/tag/VERSION
        version = page.url.rsplit("/", 1)[-1]
    if not re.fullmatch(r"\d{4}\.\d\d\.\d\d(\.\d+)?", version):
        sys.exit(f"unexpected version of yt-dlp: {version[:40]}")
    try:
        with open(os.path.join(app, "versions", "yt-dlp"), encoding="utf-8") as handle:
            if handle.read().strip() == version:
                print(f"yt-dlp {version} is the newest version")
                return
    except FileNotFoundError:
        pass
    name = FILES[platform.machine()] + ".zip"
    with fetch(f"download/{version}/SHA2-256SUMS") as response:
        sums = dict(reversed(line.split()) for line in response.read().decode().splitlines() if line.strip())
    with fetch(f"download/{version}/{name}") as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sums.get(name):
        sys.exit("the checksum of yt-dlp is wrong, so it was not installed")
    with tempfile.NamedTemporaryFile() as archive:
        archive.write(data)
        archive.flush()
        install(archive.name, version, app)
    print(f"yt-dlp was updated to {version}")


if __name__ == "__main__":
    if len(sys.argv) == 4:
        install(*sys.argv[1:])
    else:
        try:
            newest(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        except (urllib.error.URLError, TimeoutError) as exc:
            sys.exit(f"yt-dlp could not be updated: {exc}")
