"""Plays a song while it is still being downloaded."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time

from matching import FORMATS

CHUNK = 64 * 1024
START_BYTES = 192 * 1024       # enough for tags and the first seconds
START_SECONDS = 90             # how long a client may wait for the first byte
STALL_SECONDS = 45
ENCODERS = {
    "mp3": (["-c:a", "libmp3lame", "-f", "mp3"], "audio/mpeg"),
    "opus": (["-c:a", "libopus", "-f", "ogg"], "audio/ogg"),
    "ogg": (["-c:a", "libopus", "-f", "ogg"], "audio/ogg"),
    "aac": (["-c:a", "aac", "-f", "adts"], "audio/aac"),
}


class GaveUp(Exception):
    """The song cannot be played now."""


def wait_for_source(job) -> str:
    """Wait until the job is 'done' (in the library) or 'partial' (the growing file can be opened)."""
    deadline = time.monotonic() + START_SECONDS
    with job.changed:
        while True:
            if job.state == "done":
                return "done"
            if job.state == "failed":
                raise GaveUp(job.error)
            if job.source and job.hidden:  # complete, and a better file is on its way
                return "partial"
            if job.source:
                _, size, kind = job.source
                # MP4 files often keep their index at the end, so they have to be complete.
                needed = size if kind == "m4a" else min(size, START_BYTES)
                if job.bytes >= needed:
                    return "partial"
            left = deadline - time.monotonic()
            if left <= 0:
                raise GaveUp("the download takes too long, please try again in a moment")
            job.changed.wait(min(left, 5))


class GrowingFile:
    """Reads a file that another process is still writing. It stays readable after being moved or deleted."""

    def __init__(self, job):
        path, self.size, self.kind = job.source
        self.handle = open(path, "rb")  # pylint: disable=consider-using-with
        self.offset = 0

    def seek(self, offset: int):
        self.offset = offset

    def read(self, count: int = CHUNK) -> bytes:
        count = min(count, self.size - self.offset)
        if count <= 0:
            return b""
        waited = 0.0
        while True:
            data = os.pread(self.handle.fileno(), count, self.offset)
            if data:
                self.offset += len(data)
                return data
            if waited > STALL_SECONDS:
                raise GaveUp("the download stopped")
            time.sleep(0.15)
            waited += 0.15

    def close(self):
        self.handle.close()


def wants_original(job, form: str, max_rate: int, offset: int) -> bool:
    """The same rule as in Navidrome: convert only if the client asks for less than the file has."""
    if form == "raw":
        return True
    _, size, kind = job.source
    seconds = job.track.get("duration") or 0
    rate = size * 8 / 1000 / seconds if seconds else 1000
    if offset:
        return False
    if form and form != kind:
        return False
    return not max_rate or rate <= max_rate * 1.05


def byte_range(header: str, size: int):
    """(first, last) for a simple Range header, None without one."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip()) if header else None
    if not match or match.group(0) == "bytes=-":
        return None
    first, last = match.groups()
    if not first:
        return max(0, size - int(last)), size - 1
    return int(first), min(int(last) if last else size - 1, size - 1)


def send_original(handler, job):
    source = GrowingFile(job)
    try:
        part = byte_range(handler.headers.get("Range", ""), source.size)
        if part and (part[0] > part[1] or part[0] >= source.size):
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{source.size}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        first, last = part or (0, source.size - 1)
        handler.send_response(206 if part else 200)
        if part:
            handler.send_header("Content-Range", f"bytes {first}-{last}/{source.size}")
        handler.send_header("Content-Type", FORMATS[source.kind])
        handler.send_header("Content-Length", str(last - first + 1))
        handler.send_header("Accept-Ranges", "bytes")
        handler.end_headers()
        source.seek(first)
        left = last - first + 1
        while left > 0:
            data = source.read(min(CHUNK, left))
            if not data:
                raise GaveUp("the file ended early")
            handler.wfile.write(data)
            left -= len(data)
    finally:
        source.close()


def send_converted(handler, job, form: str, max_rate: int, offset: int):
    form = form if form in ENCODERS else "mp3"
    options, content_type = ENCODERS[form]
    rate = max(32, min(max_rate or 192, 320))
    source = GrowingFile(job)
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0", *(["-ss", str(offset)] if offset else []),
               "-map", "0:a:0", "-map_metadata", "-1", "-b:a", f"{rate}k", *options, "pipe:1"]
    # pylint: disable=consider-using-with
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def feed():
        try:
            while data := source.read():
                process.stdin.write(data)
            process.stdin.close()
        except (OSError, ValueError, GaveUp):
            process.kill()

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        data = process.stdout.read1(CHUNK)
        if not data:
            raise GaveUp("the conversion failed")
        handler.send_response(200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Accept-Ranges", "none")
        handler.send_chunked()
        while data:
            handler.write_chunk(data)
            data = process.stdout.read1(CHUNK)
        if process.wait(10) != 0:
            raise GaveUp("the conversion failed")
        handler.write_chunk(b"")
    finally:
        process.kill()
        process.wait()
        feeder.join(STALL_SECONDS + 5)
        process.stdout.close()
        source.close()
