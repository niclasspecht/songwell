#!/usr/bin/env python3
"""Write the newest releases and their checksums, as published by GitHub, into versions.env. Test before committing."""
import json
import os
import urllib.request

COMPONENTS = {
    "NAVIDROME": ("navidrome/navidrome", {arch: f"navidrome_{{v}}_linux_{arch}.tar.gz" for arch in ("amd64", "arm64", "armv7")}),
    "SLSKD": ("slskd/slskd", {"amd64": "slskd-{v}-linux-x64.zip", "arm64": "slskd-{v}-linux-arm64.zip", "armv7": "slskd-{v}-linux-arm.zip"}),
    "YTDLP": ("yt-dlp/yt-dlp", {"amd64": "yt-dlp_linux.zip", "arm64": "yt-dlp_linux_aarch64.zip", "armv7": "yt-dlp_linux_armv7l.zip"}),
    "QJS": ("quickjs-ng/quickjs", {"amd64": "qjs-linux-x86_64", "arm64": "qjs-linux-aarch64", "armv7": "qjs-linux-armv7"}),
    "CADDY": ("caddyserver/caddy", {arch: f"caddy_{{v}}_linux_{arch}.tar.gz" for arch in ("amd64", "arm64", "armv7")}),
    "CLOUDFLARED": ("cloudflare/cloudflared", {"amd64": "cloudflared-linux-amd64", "arm64": "cloudflared-linux-arm64",
                                               "armv7": "cloudflared-linux-armhf"}),
}
lines = ["# Tested versions of all components. scripts/update-versions.py writes this file."]
for name, (repository, files) in COMPONENTS.items():
    with urllib.request.urlopen(f"https://api.github.com/repos/{repository}/releases/latest") as response:
        release = json.load(response)
    version = release["tag_name"].lstrip("v")
    digests = {asset["name"]: asset.get("digest") or "" for asset in release["assets"]}
    lines.append(f"{name}_VERSION={version}")
    for arch, pattern in files.items():
        digest = digests[pattern.format(v=version)]
        if not digest.startswith("sha256:"):
            raise SystemExit(f"no checksum for {pattern.format(v=version)}")
        lines.append(f"{name}_SHA256_{arch}={digest[7:]}")
path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "versions.env")
with open(path, "w", encoding="utf-8") as handle:
    handle.write("\n".join(lines) + "\n")
print("\n".join(line for line in lines if "VERSION" in line))
