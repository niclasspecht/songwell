#!/usr/bin/env python3
"""Checks what the installer writes, without installing anything: options, systemd units and the web server.

    CADDY=/path/caddy python3 tests/test_config.py
"""
import http.client
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CADDY = os.environ["CADDY"]
WORK = tempfile.mkdtemp(prefix="songwell-config-")
NAVIDROME, SONGWELL, FRONT = 24633, 24634, 24635


def installer(options: str, commands: str) -> subprocess.CompletedProcess:
    """Load the functions of install.sh with all folders inside WORK and run some of them."""
    with open(os.path.join(ROOT, "install.sh"), encoding="utf-8") as handle:
        script = handle.read().rsplit("\n{ main", 1)[0]
    script += f"""
CONF_DIR={WORK}/etc; CONF=$CONF_DIR/install.conf; APP_DIR={WORK}/opt; UNITS={WORK}/units; WORK={WORK}/tmp; LOG={WORK}/log
mkdir -p $CONF_DIR $APP_DIR/bin $UNITS $WORK
cp -f '{CADDY}' $APP_DIR/bin/caddy
systemctl() {{ :; }}
read_options {options}
check_options
{commands}
"""
    return subprocess.run(["bash", "-s"], input=script, text=True, capture_output=True, check=False)


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"{self.server.name} {self.headers.get('X-Forwarded-For')} {self.headers.get('X-Forwarded-Proto')}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def backend(test, name, port):
    """A stand-in that answers with its name. The returned function stops it."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Backend)
    server.name = name
    threading.Thread(target=server.serve_forever, daemon=True).start()
    running = [server]

    def stop():
        while running:
            running.pop().shutdown()
            server.server_close()
    test.addCleanup(stop)
    return stop


class Options(unittest.TestCase):
    def test_bad_values(self):
        for bad in ("--access moon", "--access public --domain 'a b'", "--access lan --port 0", "--access lan --port 70000",
                    "--access lan --music-dir /home/me/music", "--access lan --music-dir '/srv/a$(id)'", "--access cloudflare",
                    "--access lan --share maybe", "--unknown 1", "--access", "--access lan --admin-user songwell"):
            result = installer(bad, "echo accepted")
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertIn("Error:", result.stderr, bad)

    def test_good_values(self):
        token = "eyJ" + "a" * 100
        for good in ("--access lan --port 8088", "--access public --domain music.example.org --email me@example.org",
                     f"--access cloudflare --domain music.example.org --cloudflare-token {token}", "--access lan --music-dir /mnt/nas/music/"):
            result = installer(good, "echo accepted")
            self.assertEqual(result.stdout.strip(), "accepted", result.stderr)


class Units(unittest.TestCase):
    def test_units(self):
        token = "eyJ" + "a" * 100
        result = installer(f"--access cloudflare --domain a.example.org --cloudflare-token {token}", "write_units")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = sorted(os.listdir(f"{WORK}/units"))
        self.assertEqual(names, [f"songwell{part}" for part in ("-caddy.service", "-navidrome.service", "-slskd.service", "-tunnel.service",
                                                          "-ytdlp.service", "-ytdlp.timer", ".service")])
        for name in names:
            with open(f"{WORK}/units/{name}", encoding="utf-8") as handle:
                text = handle.read()
            for line in text.splitlines():
                self.assertRegex(line, r"^(\[\w+\]|[A-Z]\w+=.*|)$", name)
            if name.endswith(".service"):
                self.assertIn("NoNewPrivileges=yes", text)
            self.assertNotIn(token, text, "secrets do not belong into units, everybody can read them")
        if shutil.which("systemd-analyze"):
            check = subprocess.run(["systemd-analyze", "verify", *(f"{WORK}/units/{name}" for name in names)],
                                   capture_output=True, text=True, check=False)
            problems = [line for line in check.stderr.splitlines() if "songwell" in line and "not executable" not in line
                        and "No such file" not in line]
            self.assertEqual(problems, [])


class WebServer(unittest.TestCase):
    def test_all_modes_are_valid(self):
        token = "eyJ" + "a" * 100
        for options in ("--access lan --port 8088", "--access public --ip 203.0.113.5", "--access public --ip 203.0.113.5 --tls internal",
                        "--access public --domain music.example.org --email me@example.org", "--access tailscale", "--access funnel",
                        f"--access cloudflare --domain music.example.org --cloudflare-token {token}"):
            result = installer(options, "write_caddyfile")  # validates with Caddy itself
            self.assertEqual(result.returncode, 0, options + result.stderr)

    def run_caddy(self, options):
        result = installer(options, "write_caddyfile")
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(f"{WORK}/opt/Caddyfile", encoding="utf-8") as handle:
            text = handle.read()
        text = re.sub(r"\b(4530|4533|4534|8088)\b", lambda m: str({"4533": NAVIDROME, "4534": SONGWELL}.get(m[0], FRONT)), text)
        with open(f"{WORK}/Caddyfile", "w", encoding="utf-8") as handle:
            handle.write(text)
        environment = {**os.environ, "HOME": WORK, "XDG_DATA_HOME": WORK, "XDG_CONFIG_HOME": WORK}
        # pylint: disable=consider-using-with
        process = subprocess.Popen([CADDY, "run", "--config", f"{WORK}/Caddyfile", "--adapter", "caddyfile"], env=environment, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (process.terminate(), process.wait()))
        for _ in range(50):
            try:
                self.get("/ping")
                return
            except OSError:
                time.sleep(0.1)
        self.fail("Caddy did not start")

    @staticmethod
    def get(path, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", FRONT, timeout=10)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        result = response.status, response.read().decode()
        connection.close()
        return result

    def test_routes(self):
        backend(self, "navidrome", NAVIDROME)
        stop_songwell = backend(self, "songwell", SONGWELL)
        self.run_caddy("--access lan --port 8088")
        for path, wanted in {"/": "navidrome", "/api/song": "navidrome", "/rest/search3?query=x": "songwell", "/well/": "songwell",
                             "/rest/stream?id=abc": "navidrome", "/rest/stream.view?u=a&id=abc": "navidrome", "/rest/stream?id=sw-t-1": "songwell",
                             "/rest/stream": "songwell", "/rest/getCoverArt.view?id=sw-al-1": "songwell", "/rest/getCoverArt?id=al-1": "navidrome",
                             "/rest/star?id=abc": "songwell"}.items():
            self.assertEqual(self.get(path, {"X-Forwarded-For": "6.6.6.6"})[1], f"{wanted} 127.0.0.1 http", path)
        self.assertEqual(self.get("/well")[0], 302)
        # Apps keep their library when Songwell itself is down.
        stop_songwell()
        self.assertEqual(self.get("/rest/ping")[1].split()[0], "navidrome")

    def test_tunnel_visitor(self):
        backend(self, "navidrome", NAVIDROME)
        backend(self, "songwell", SONGWELL)
        self.run_caddy("--access tailscale")
        self.assertEqual(self.get("/well/", {"X-Forwarded-For": "100.64.0.9", "X-Forwarded-Proto": "https"})[1], "songwell 100.64.0.9 https")
        self.assertEqual(self.get("/well/", {"X-Forwarded-For": "6.6.6.6", "Cf-Connecting-Ip": "198.51.100.7"})[1].split()[1], "198.51.100.7")


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
