<div align="center">

<img src="app/static/icon.svg" alt="" width="96">

# Songwell

**Your own music streaming service.**<br>
One command installs a music server for your favourite music app. Search for any song in the app, press play, and it is yours.

[![CI](https://github.com/niclasspecht/songwell/actions/workflows/ci.yml/badge.svg)](https://github.com/niclasspecht/songwell/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-ffb27d)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/niclasspecht/songwell?color=ffb27d)](https://github.com/niclasspecht/songwell/commits/main)
[![Stars](https://img.shields.io/github/stars/niclasspecht/songwell?style=flat&color=ffb27d)](https://github.com/niclasspecht/songwell/stargazers)<br>
![Linux](https://img.shields.io/badge/Linux-Debian%20%C2%B7%20Ubuntu%20%C2%B7%20Fedora%20%C2%B7%20Alma%20%C2%B7%20Arch%20%C2%B7%20openSUSE-2b2350?logo=linux&logoColor=white)
![Navidrome](https://img.shields.io/badge/Navidrome-included-0084ff)
![Soulseek](https://img.shields.io/badge/Soulseek-included-2b2350)

[Quick start](#quick-start) · [Features](#features) · [Sources](#where-new-songs-come-from) · [Access](#how-to-reach-your-server) · [Apps](#apps) · [Managing](#managing-the-server) · [FAQ](#faq)

<img src="docs/search.png" alt="Searching for music in the Songwell web interface" width="760">

</div>

## Why

[Navidrome](https://www.navidrome.org) is a wonderful music server, and there are great apps for it. But it only plays what you have already collected. Songwell closes that gap: it sits between your app and Navidrome and adds an online catalog to every search. Play a song that you do not have yet, and Songwell fetches it from [Soulseek](https://www.slsknet.org) or YouTube, starts playing while it is still downloading, and files it neatly in your library with tags, cover and synced lyrics.

It is made to stay: updates, backups and settings take one command or one click.

## Quick start

You need a Linux server, a Raspberry Pi or an old PC with systemd (amd64, arm64 or armv7) and root access:

```bash
curl -fsSL https://raw.githubusercontent.com/niclasspecht/songwell/main/install.sh | sudo bash
```

The installer asks how you want to reach your music and for a Soulseek login, and prints everything you need:

```text
  Music server:   https://music.example.org
  Add music:      https://music.example.org/well/
  User:           admin
  Password:       (generated for you)
  Music folder:   /srv/songwell/music
```

Enter the address, user and password in your music app. That's it.

<details>
<summary>Prefer to read the code before running it?</summary>

```bash
git clone https://github.com/niclasspecht/songwell.git
cd songwell
less install.sh
sudo ./install.sh
```

</details>

## Features

- **Search everything in your app:** results from the catalog appear next to your own music, with covers, albums and whole discographies.
- **The song you mean comes first:** results are sorted by how well they fit and how well known they are, not by who has the same title.
- **Press play:** a new song starts while it is still downloading, and stays in your library.
- **Works like a library:** star a song or an album, or add it to a playlist, and Songwell gets it first. Albums that you have only partly show their missing songs.
- **Two ways to every song:** Soulseek for quality, YouTube for speed and for everything that nobody shares. [You choose](#where-new-songs-come-from) which one goes first.
- **Lossless at home, small on the road:** FLAC is preferred; for apps that ask for less, the server converts to Opus or MP3 while playing.
- **The right song:** files are compared by title, artist, album and length, and checked after the download. Live versions, remixes and broken rips are refused.
- **Clean library:** `Artist/Album (Year)/01 Title.flac` with consistent tags, cover and synced lyrics. Your existing music folder works too.
- **Reachable your way:** HTTPS with or without a domain, home network, Tailscale or Cloudflare Tunnel.
- **Several users:** everyone gets their own Navidrome account, playlists and history. Adding music can be limited to administrators.
- **Small and separate:** no Docker, no database server. All parts are downloaded with verified checksums and run without root rights.

## Where new songs come from

Pick one in the web interface under **Settings**:

| Choice | What happens when you play a new song |
| --- | --- |
| Only Soulseek | Best quality, often lossless. Rare songs may be missing |
| **Soulseek first, then YouTube** (default) | Best quality first. If Soulseek has nothing after about 25 seconds, YouTube steps in |
| Play YouTube, keep Soulseek | Music after about 4 seconds, while Soulseek looks for a better file in the background. That one stays in your library |
| YouTube first, then Soulseek | Fastest and smallest (3 MB per song), in medium quality |

YouTube needs no account, so music plays even before Soulseek is set up. Its sound is AAC with about 130 kbit/s and is saved unchanged; turning it into FLAC would only make it bigger. If YouTube has no matching recording or refuses your server, which happens mostly with rented servers, SoundCloud is tried as well.

**Sharing** on Soulseek is a switch in the web interface under **Soulseek**. It is off at first. Next to it you see how many files are shared; new songs follow within six hours.

## How to reach your server

| Choice | Good for | What you need |
| --- | --- | --- |
| `public` | Rented servers | Ports 80 and 443. HTTPS works with a domain, or with the bare IP address |
| `lan` | At home only | Nothing. No HTTPS and not reachable from outside |
| `tailscale` | You and your devices, everywhere | A free [Tailscale](https://tailscale.com) account and its app on your phone. The safest choice at home |
| `funnel` | Everyone, without open ports | A Tailscale account. Gives you a public HTTPS address; Tailscale limits the bandwidth |
| `cloudflare` | Everyone, without open ports | A domain at Cloudflare and a tunnel token |

Change your mind at any time, for example with `songwell setup --access tailscale`.

<details>
<summary>Setting up the Cloudflare Tunnel</summary>

1. Open [Cloudflare Zero Trust](https://one.dash.cloudflare.com), go to **Networks → Tunnels** and create a tunnel of the type *Cloudflared*.
2. Copy the token, the long text that starts with `eyJ`, from the install command that is shown. You do not need to run that command.
3. Add a public hostname, such as `music.example.org`, with the service `http://localhost:4530`.
4. Run the installer and choose Cloudflare, or:

```bash
songwell setup --access cloudflare --domain music.example.org --cloudflare-token eyJ…
```

Cloudflare's terms restrict serving [video and other large files](https://developers.cloudflare.com/fundamentals/reference/policies-compliances/delivering-videos-with-cloudflare/) through its network on normal plans, and leave open what that means for a private music server. For heavy use, choose another way.

</details>

At home, forward TCP port 50300 in your router to the server for better Soulseek connections. It works without, but finds fewer sources.

## Apps

Songwell speaks the [Subsonic API](https://opensubsonic.netlify.app), so any app for Subsonic, OpenSubsonic or Navidrome can connect. New music shows up in apps that **search on the server**. Some apps copy the whole library to the phone and search there; they play everything you have, but find new music only after you have added it in the web interface.

To save mobile data, set a lower bit rate for cellular connections in the app. The server then sends, for example, 128 kbit/s Opus instead of FLAC.

The first play of a new song usually takes a few seconds, because a source has to be found. If an app gives up too early, play the song again: the download goes on in the background.

Fading from one song into the next (crossfade) is done by the app, not by the server, so look for it in the app's settings. [Narjo](https://apps.apple.com/us/app/narjo/id6748359006) for iPhone, for example, has it.

## Web interface

Open `/well/` on your server and sign in with your Navidrome account.

<div align="center">
<img src="docs/album.png" alt="An album with songs that are in the library, on their way and missing" width="620">
</div>

| Area | What you can do |
| --- | --- |
| Search | Find songs, albums and artists; add single songs or whole albums |
| Downloads | See progress, cancel, try again |
| Soulseek | Change the login, turn sharing on or off |
| Settings | Where new songs come from, preferred quality, who may add music, free space reserve, lyrics, online search in apps |
| Activity | What happened, and why a download failed |

Users, passwords and playback are managed in Navidrome itself, at `/`.

## Managing the server

```bash
songwell info        # address and login
songwell status      # services and disk space
songwell logs        # follow the log
songwell soulseek    # change the Soulseek login
songwell setup       # run the installer again, with options to change something
songwell update      # newest version of everything
songwell update-youtube  # newest yt-dlp now; happens every night anyway
songwell backup      # accounts, playlists, play counts and settings in one file
songwell restore FILE
songwell uninstall   # your music always stays
```

<details>
<summary>All installer options, for unattended installations</summary>

| Option | Meaning | Default |
| --- | --- | --- |
| `--access MODE` | `public`, `lan`, `tailscale`, `funnel` or `cloudflare` | `public` with a public IP address, else `lan` |
| `--domain NAME` | Domain for `public`, or hostname of the Cloudflare Tunnel | none |
| `--ip ADDRESS` | Public IPv4 address | detected |
| `--email ADDRESS` | Contact address for Let's Encrypt | none |
| `--tls internal` | Self-signed certificate; most apps refuse it | Let's Encrypt |
| `--port NUMBER` | Port for `lan` | `80` |
| `--cloudflare-token TOKEN` | Token of the Cloudflare Tunnel | none |
| `--tailscale-key KEY` | Auth key for Tailscale | sign in with a link |
| `--soulseek-user NAME` | Soulseek account; the password comes from `$SOULSEEK_PASSWORD` or is asked for | none |
| `--share yes` | Share the music library on Soulseek | `no` |
| `--music-dir PATH` | Folder with your music | `/srv/songwell/music` |
| `--admin-user NAME` | First administrator | `admin` |
| `--yes` | Ask nothing | |

Settings of Navidrome itself, such as Last.fm, belong into `/etc/songwell/navidrome.toml`, followed by `songwell restart`.

</details>

## How it works

```mermaid
flowchart LR
    A[Music app] --> C[Caddy, HTTPS]
    C -->|your music| N[Navidrome]
    C -->|search, new songs| S[Songwell]
    S --> N
    S -->|titles and covers| D[Online catalog]
    S -->|find and fetch| K[slskd / Soulseek]
    S -->|second source| Y[yt-dlp / YouTube]
    Y --> M
    K -->|checked and tagged| M[(Music folder)]
    M --> N
```

The app asks Navidrome's API as usual. Songwell passes the question on and adds matches from the catalog to the answer. When such an entry is played, it searches Soulseek or YouTube, picks the best file and streams it while it arrives. Afterwards the entry turns into the real song in your library. Everything that you already have goes straight to Navidrome, and if Songwell itself ever fails, your library keeps working.

## Privacy and security

- The search words you type are sent to the catalog, the public API of Deezer. Artist and title of new songs are sent to the Soulseek network, YouTube and SoundCloud, depending on your choice. They also go to [LRCLIB](https://lrclib.net) for lyrics. No accounts or listening habits are sent, and Navidrome's usage statistics are switched off. The online search can be turned off in the settings.
- Soulseek connects computers directly, so other users can see the IP address of your server.
- Sharing is **off** until you turn it on. Soulseek lives from sharing, so please share music that you may distribute.
- Only the web server and the Soulseek port (50300) can be reached from outside. The Soulseek client has its own system user: it can read your music, but neither change it nor see any accounts.
- Generated passwords are stored in `/etc/songwell`, readable by root only.

Found a security problem? Please [report it privately](https://github.com/niclasspecht/songwell/security/advisories/new).

## FAQ

<details>
<summary>Where do I get a Soulseek account?</summary>

Choose a name and a password that nobody uses yet. The account is created at the first login. If Songwell does not connect, the name is probably taken: try another one.

</details>

<details>
<summary>A song is not found</summary>

Soulseek consists of people who are online right now, and on YouTube only recordings with the right title, artist and length are accepted. Rare music may work later or with another version of the song. The reason is shown under Downloads and Activity in the web interface. Sharing music and opening port 50300 both help.

</details>

<details>
<summary>YouTube does not work</summary>

YouTube often refuses the addresses of rented servers ("Sign in to confirm you're not a bot"). Songwell then uses SoundCloud and tries YouTube again after half an hour. At home this is rare. YouTube also changes its website often; `songwell update-youtube` gets the newest yt-dlp.

</details>

<details>
<summary>Can I use my existing music collection?</summary>

Yes, pass its folder with `--music-dir`. Existing files are never changed; Songwell only adds new ones. The user `songwell` needs write access, and the installer tells you if it is missing.

</details>

<details>
<summary>Can I move over from an existing Navidrome?</summary>

Songwell brings its own Navidrome and stops if the port is taken. Stop the old one, install with the same music folder, and create your users again.

</details>

<details>
<summary>My app shows a certificate error</summary>

Let's Encrypt could not reach the server, so a self-signed certificate is used for now. Open port 80 at your provider and run `songwell setup`. `songwell logs caddy` shows the reason.

</details>

<details>
<summary>Why are songs loaded one after another?</summary>

The Soulseek server blocks clients that search too often. Songwell stays below that limit, looks up whole albums with a single search, and always puts the song you are waiting for first.

</details>

## Contributing

Bug reports and pull requests are welcome. The service in `app/` uses only the Python standard library.

```bash
python3 tests/test_units.py                                       # choosing files, names, formats
CADDY=/path/caddy python3 tests/test_config.py                    # what the installer writes
NAVIDROME=/path/navidrome SLSKD=/path/slskd python3 tests/e2e.py  # everything together, no accounts needed
YTDLP=/path/yt-dlp QJS=/path/qjs python3 tests/real_youtube.py    # three free songs from the real YouTube
```

The end-to-end test starts a real Navidrome and two real slskd programs with a tiny Soulseek server of its own. Every push also runs the installer on ten Linux distributions. `scripts/update-versions.py` moves all components to their newest release.

## Legal

Songwell is a tool for music that you are allowed to download and share, such as your own recordings, public domain and Creative Commons works. Downloading or sharing protected music without permission is illegal in most countries. The terms of YouTube and SoundCloud do not allow downloads without their consent. You are responsible for how you use it.

Released under the [MIT License](LICENSE). Built on [Navidrome](https://www.navidrome.org), [slskd](https://github.com/slskd/slskd), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [QuickJS-NG](https://github.com/quickjs-ng/quickjs), [Caddy](https://caddyserver.com) and [FFmpeg](https://ffmpeg.org), but not affiliated with these projects, Soulseek, YouTube, SoundCloud, Deezer or LRCLIB. The idea of a second source came from [musikat](https://github.com/soggy8/musikat).
