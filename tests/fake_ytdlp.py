#!/usr/bin/env python3
"""Stands in for yt-dlp in the end-to-end test: finds some recordings and "downloads" noise."""
import json
import os
import subprocess
import sys

SECONDS = 40
request = sys.argv[-1]
base = os.environ["FAKE_YTDLP_DIR"]


def page(number, title, seconds, channel="Song & Well Orchestra"):
    youtube = f"https://www.youtube.com/watch?v=abcdefgh{number}"
    return {"id": f"abcdefgh{number}", "title": title, "duration": seconds, "channel": channel, "view_count": 1000,
            "url": youtube if request.startswith("yt") else f"https://api.soundcloud.com/tracks/{number}"}


if "search" in request.split(":")[0]:
    print(json.dumps({"entries": [
        page(100, "First Tone (Live)", SECONDS), page(101, "First Tone (Official Video)", SECONDS + 9), page(701, "First Tone", SECONDS),
        page(702, "Song & Well Orchestra - Second Tone", SECONDS, "Somebody"), page(704, "Nobody Has This", SECONDS)]}))
elif "youtube" in request and os.path.exists(os.path.join(base, "refuse")):
    sys.exit("ERROR: [youtube] abc: Sign in to confirm you’re not a bot.")
else:
    target = sys.argv[sys.argv.index("--output") + 1].replace("%(ext)s", "m4a")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"anoisesrc=d={SECONDS}:c=pink:a=0.4", "-b:a", "128k", target], check=True)
