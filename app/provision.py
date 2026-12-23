#!/usr/bin/env python3
"""Creates the administrator and Songwell's service account in a new Navidrome. Used by the installer.

Reads ADMIN_USER, ADMIN_PASSWORD, NAVIDROME_USER and NAVIDROME_PASSWORD from the environment.
"""
import json
import os
import sys
import time
import urllib.error

import navidrome
from common import NAVIDROME_PASSWORD, NAVIDROME_URL, NAVIDROME_USER, Rejected, Unavailable, fetch

JSON = {"Content-Type": "application/json"}


def wait_until_ready(seconds: int = 180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            fetch(f"{NAVIDROME_URL}/ping", timeout=5)
            return
        except OSError:
            time.sleep(1)
    sys.exit("Navidrome did not start in time, see: songwell logs navidrome")


def main():
    wait_until_ready()
    try:
        navidrome.login(NAVIDROME_USER, NAVIDROME_PASSWORD)
        return  # installed before
    except Rejected:
        pass
    user, password = os.environ["ADMIN_USER"], os.environ["ADMIN_PASSWORD"]
    try:
        fetch(f"{NAVIDROME_URL}/auth/createAdmin", json.dumps({"username": user, "password": password}).encode(), JSON)
    except urllib.error.HTTPError as exc:
        if exc.code != 403:  # 403: there is an administrator already
            sys.exit(f"Navidrome did not create the administrator (HTTP {exc.code})")
    try:
        token = navidrome.login(user, password)["token"]
        account = {"userName": NAVIDROME_USER, "name": "Songwell service", "password": NAVIDROME_PASSWORD, "isAdmin": True}
        fetch(f"{NAVIDROME_URL}/api/user", json.dumps(account).encode(), {**JSON, "X-ND-Authorization": f"Bearer {token}"})
    except (Rejected, Unavailable, OSError) as exc:
        sys.exit(f"The service account could not be created: {exc}")


if __name__ == "__main__":
    main()
