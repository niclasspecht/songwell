#!/usr/bin/env python3
"""Songwell: lets any Subsonic app find and play music that is not in the Navidrome library yet.

It sits between the apps and Navidrome. Only the Python standard library is used. Listens on localhost; Caddy adds HTTPS.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import soulseek
from common import PORT, STATE_DIR, VERSION, Rejected, Settings
from downloads import Downloads, Store
from navidrome import Library
from subsonic import MAX_BODY, Request, Subsonic
from web import Activity, Web, parse_query

log = logging.getLogger("songwell")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Songwell"
    sys_version = ""
    timeout = 120
    subsonic: Subsonic
    web: Web

    def handle_one_request(self):
        self.answered = self.chunked = False
        super().handle_one_request()

    def client_ip(self) -> str:
        """Caddy is the only one who can connect, and it always sets this header."""
        return self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[-1].strip()

    # --- Sending ---

    def send_response(self, code, message=None):
        self.answered = True
        super().send_response(code, message)

    def send_data(self, status: int, data: bytes, content_type: str, headers: dict = None):
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_chunked(self):
        """Finish the headers of an answer whose length is unknown."""
        self.chunked = self.request_version != "HTTP/1.0"
        if self.chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Connection", "close")
        self.end_headers()

    def write_chunk(self, data: bytes):
        if self.chunked:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        else:
            self.wfile.write(data)

    # --- Receiving ---

    def _body(self):
        length = self.headers.get("Content-Length", "0")
        if self.headers.get("Transfer-Encoding") or not length.isdigit() or int(length) > MAX_BODY:
            self.close_connection = True
            self.send_data(413, b"", "")
            return None
        return self.rfile.read(int(length))

    def do_GET(self):
        body = self._body()
        if body is None:
            return
        parts = urllib.parse.urlsplit(self.path)
        try:
            if parts.path.startswith("/rest/"):
                self.subsonic.handle(Request(self, body))
            elif parts.path.startswith("/well/"):
                self.web.handle(self, parts.path[len("/well/"):], parse_query(parts.query), body)
            elif parts.path == "/health":
                self.send_data(200, b"ok", "text/plain")
            else:
                self.send_data(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True  # the app has stopped listening
        except Exception:  # pylint: disable=broad-except
            log.exception("error in %s", parts.path)
            self.close_connection = True
            if not self.answered:
                self.send_data(500, b"internal error", "text/plain")

    do_POST = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_GET

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        """No access log: addresses contain login data."""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def serve():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    activity = Activity()
    log.addHandler(activity)
    settings = Settings(os.path.join(STATE_DIR, "settings.json"))
    downloads = Downloads(Store(os.path.join(STATE_DIR, "songwell.db")), settings, Library())
    Handler.subsonic = Subsonic(downloads, settings)
    Handler.web = Web(downloads, settings, activity)
    downloads.start()
    log.info("Songwell %s is ready", VERSION)
    Server(("127.0.0.1", PORT), Handler).serve_forever()


def main():
    parser = argparse.ArgumentParser(prog="songwell.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the service (default)")
    config = commands.add_parser("soulseek", help="write the slskd configuration; the password is read from standard input")
    config.add_argument("--username")
    config.add_argument("--share", choices=("yes", "no"))
    arguments = parser.parse_args()
    if arguments.command == "soulseek":
        old = soulseek.read_login()
        name, password = old["username"], old["password"]
        if arguments.username is not None:
            name, password = arguments.username, sys.stdin.readline().rstrip("\n")
        share = old["share"] if arguments.share is None else arguments.share == "yes"
        try:
            soulseek.write_config(name, password, share)
        except Rejected as exc:
            sys.exit(f"Error: {exc}")
    else:
        serve()


if __name__ == "__main__":
    main()
