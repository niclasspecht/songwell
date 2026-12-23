#!/usr/bin/env bash
# Songwell: a music server with Navidrome, Soulseek and secure remote access for Linux servers with systemd.
# Safe to run again: it updates the software and keeps settings, accounts and music.
set -Eeuo pipefail

REPO="${SONGWELL_REPO:-niclasspecht/songwell}"
REF="${SONGWELL_REF:-refs/heads/main}"

CONF_DIR=/etc/songwell
CONF="$CONF_DIR/install.conf"
CREDENTIALS="$CONF_DIR/credentials"
APP_DIR=/opt/songwell
STATE_DIR=/var/lib/songwell
LOG=/var/log/songwell-install.log
UNITS=/etc/systemd/system
INNER_PORT=4530   # where tunnels find the web server

usage() {
  cat <<'USAGE'
Usage: sudo ./install.sh [options]

Without options the installer asks a few questions.

How the server is reached (--access):
  public              from the internet with HTTPS; needs ports 80 and 443
  lan                 only in the home network, without HTTPS
  tailscale           only from your own devices, with Tailscale
  funnel              from the internet, with Tailscale Funnel; no open ports needed
  cloudflare          from the internet, with a Cloudflare Tunnel; no open ports needed

Options:
  --access MODE             one of the above
  --domain NAME             public: use this domain (default: the IP address)
  --ip ADDRESS              public: IPv4 address (default: detected)
  --email ADDRESS           public: contact address for Let's Encrypt
  --tls auto|internal       public: Let's Encrypt or a self-signed certificate (default: auto)
  --port NUMBER             lan: port of the web server (default: 80)
  --cloudflare-token TOKEN  cloudflare: token of the tunnel
  --domain NAME             cloudflare: public hostname of the tunnel
  --tailscale-key KEY       tailscale, funnel: auth key (default: sign in with a link)
  --soulseek-user NAME      Soulseek account; the password is asked for or read from $SOULSEEK_PASSWORD
  --share yes|no            share the music library on Soulseek (default: no)
  --music-dir PATH          folder with your music (default: /srv/songwell/music)
  --admin-user NAME         first administrator of Navidrome (default: admin)
  --yes                     ask nothing and use the defaults
  -h, --help                show this help
USAGE
}

say()  { printf '\n\033[1;33m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }
quiet() {
  if ! "$@" >>"$LOG" 2>&1; then
    tail -n 25 "$LOG" >&2
    die "command failed: $* (full log: $LOG)"
  fi
}
has() { command -v "$1" >/dev/null 2>&1; }

# --- Options and questions -------------------------------------------------------

read_options() {
  # Values from an earlier run are the defaults.
  ACCESS="" DOMAIN="" IP="" EMAIL="" TLS=auto HTTP_PORT=80 ADMIN_USER=admin MUSIC_DIR=/srv/songwell/music
  CLOUDFLARE_TOKEN="" TAILSCALE_KEY="" SOULSEEK_USER="" SHARE="" ASK=1
  # shellcheck disable=SC1090
  if [[ -f "$CONF" ]]; then . "$CONF"; ASK=0; fi
  local option
  while (($#)); do
    option="$1"
    case "$option" in
      -h|--help) usage; exit 0 ;;
      --yes) ASK=0; shift; continue ;;
      --access|--domain|--ip|--email|--tls|--port|--cloudflare-token|--tailscale-key|--soulseek-user|--share|--music-dir|--admin-user) ;;
      *) usage >&2; die "unknown option: $option" ;;
    esac
    (($# >= 2)) || die "$option needs a value"
    ASK=0
    case "$option" in
      --access) ACCESS="$2" ;;
      --domain) DOMAIN="$2" ;;
      --ip) IP="$2"; DOMAIN="" ;;
      --email) EMAIL="$2" ;;
      --tls) TLS="$2" ;;
      --port) HTTP_PORT="$2" ;;
      --cloudflare-token) CLOUDFLARE_TOKEN="$2" ;;
      --tailscale-key) TAILSCALE_KEY="$2" ;;
      --soulseek-user) SOULSEEK_USER="$2" ;;
      --share) SHARE="$2" ;;
      --music-dir) MUSIC_DIR="${2%/}" ;;
      --admin-user) ADMIN_USER="$2" ;;
    esac
    shift 2
  done
}

check_options() {
  # These values end up in configuration files, so only allow harmless characters.
  [[ "$ACCESS" =~ ^(public|lan|tailscale|funnel|cloudflare)$ ]] || die "--access must be public, lan, tailscale, funnel or cloudflare"
  [[ -z "$DOMAIN" || "$DOMAIN" =~ ^([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]([A-Za-z0-9-]*[A-Za-z0-9])$ ]] || die "invalid domain: $DOMAIN"
  [[ -z "$IP" || "$IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "invalid IPv4 address: $IP"
  [[ -z "$EMAIL" || "$EMAIL" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$ ]] || die "invalid e-mail address: $EMAIL"
  [[ "$TLS" == auto || "$TLS" == internal ]] || die "--tls must be auto or internal"
  [[ "$HTTP_PORT" =~ ^[1-9][0-9]{0,4}$ && "$HTTP_PORT" -lt 65536 ]] || die "invalid port: $HTTP_PORT"
  [[ -z "$SHARE" || "$SHARE" == yes || "$SHARE" == no ]] || die "--share must be yes or no"
  [[ "$ADMIN_USER" =~ ^[A-Za-z0-9._-]+$ && "$ADMIN_USER" != songwell ]] || die "invalid user name: $ADMIN_USER"
  [[ -z "$CLOUDFLARE_TOKEN" || "$CLOUDFLARE_TOKEN" =~ ^[A-Za-z0-9+/=_-]{50,}$ ]] || die "this does not look like a Cloudflare Tunnel token"
  [[ "$MUSIC_DIR" =~ ^/[A-Za-z0-9._/-]+$ && "$MUSIC_DIR" != *..* ]] || die "invalid music path (letters, digits, dots, dashes only): $MUSIC_DIR"
  [[ ! "$MUSIC_DIR" =~ ^/(home|root|tmp|run|proc|sys|dev|etc|usr|boot)(/|$) ]] || die "choose a music path outside of system and home folders, for example /srv/songwell/music or /mnt/music"
  if [[ "$ACCESS" == cloudflare ]]; then
    [[ -n "$CLOUDFLARE_TOKEN" || -f "$CONF_DIR/tunnel.env" ]] || die "Cloudflare needs --cloudflare-token"
    [[ -n "$DOMAIN" ]] || die "Cloudflare needs --domain with the public hostname of the tunnel"
  fi
}

ask() { # variable, question, default
  local reply
  read -r -p "$2${3:+ [$3]}: " reply </dev/tty || true
  printf -v "$1" '%s' "${reply:-$3}"
}

private_address() {
  [[ "$1" =~ ^(10|127)\.|^192\.168\.|^169\.254\.|^172\.(1[6-9]|2[0-9]|3[01])\.|^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\. ]]
}
local_address() { ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p'; }

ask_questions() {
  local address choice=2
  address="$(local_address)"
  if [[ -n "$address" ]] && ! private_address "$address"; then choice=1; fi
  cat <<'MENU'

How do you want to reach your music?

  1) From everywhere, directly   server with a public IP address; HTTPS with or without a domain
  2) Only at home                no HTTPS, nothing reachable from the internet
  3) From my own devices         Tailscale; safe, works behind every router
  4) From everywhere, Tailscale  public address by Tailscale Funnel, no open ports
  5) From everywhere, Cloudflare Cloudflare Tunnel with your own domain, no open ports

MENU
  ask choice "Your choice" "$choice"
  case "$choice" in
    1) ACCESS=public; ask DOMAIN "Domain that points to this server (empty: use the IP address)" "" ;;
    2) ACCESS=lan ;;
    3) ACCESS=tailscale ;;
    4) ACCESS=funnel ;;
    5) ACCESS=cloudflare
       echo "Create a tunnel at https://one.dash.cloudflare.com (Networks > Tunnels), add a public hostname with the"
       echo "service http://localhost:$INNER_PORT and copy the token from the install command."
       ask DOMAIN "Public hostname, for example music.example.org" ""
       ask CLOUDFLARE_TOKEN "Token" "" ;;
    *) die "please choose a number from 1 to 5" ;;
  esac
  ask MUSIC_DIR "Folder for music (may already contain some)" "$MUSIC_DIR"
  MUSIC_DIR="${MUSIC_DIR%/}"
  echo
  echo "New music comes from Soulseek in the best quality. Enter your account, or a new name and password: the account is"
  echo "created at the first login. Do not reuse a password. Leave the name empty to do this later in the web interface;"
  echo "until then songs come from YouTube."
  ask SOULSEEK_USER "Soulseek user name" ""
  if [[ -n "$SOULSEEK_USER" ]]; then
    ask_password
    echo "Soulseek lives from sharing. Only share music that you may distribute."
    ask SHARE "Share your music library with other Soulseek users? (yes/no)" no
  fi
}

ask_password() {
  if [[ -n "${SOULSEEK_PASSWORD:-}" ]]; then return; fi
  { : </dev/tty; } 2>/dev/null || die "set the Soulseek password in the variable SOULSEEK_PASSWORD"
  read -r -s -p "Soulseek password: " SOULSEEK_PASSWORD </dev/tty
  echo
}

# --- Checks ------------------------------------------------------------------------

check_system() {
  [[ -d /run/systemd/system ]] || die "this needs a system running systemd"
  case "$(uname -m)" in
    x86_64|amd64) ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    armv7l|armv8l) ARCH=armv7 ;;
    *) die "there are no packages for $(uname -m)" ;;
  esac
  local manager
  for manager in apt-get dnf pacman zypper; do
    if has "$manager"; then MANAGER="$manager"; break; fi
  done
  [[ -n "${MANAGER:-}" ]] || die "this needs apt, dnf, pacman or zypper"
  local free
  free="$(df --output=avail -BG /opt 2>/dev/null | tail -n 1 | tr -dc 0-9)"
  ((${free:-9} >= 2)) || die "at least 2 GB of free disk space is needed, found ${free} GB"
}

wait_for_apt() {
  # Fresh servers often run unattended upgrades right after booting.
  local i
  for ((i = 0; i < 60; i++)); do
    if ! fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock >/dev/null 2>&1; then return; fi
    ((i)) || echo "Waiting for another package installation to finish..."
    sleep 5
  done
  die "another process keeps the package manager locked"
}

install_packages() {
  local missing=() tool
  for tool in curl tar python3 ffmpeg ip runuser; do has "$tool" || missing+=("$tool"); done
  if ((${#missing[@]})); then
    case "$MANAGER" in
      apt-get)
        export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
        if has fuser; then wait_for_apt; fi
        quiet apt-get -o Acquire::Retries=3 update
        quiet apt-get install -y --no-install-recommends -o Acquire::Retries=3 ca-certificates curl tar python3 ffmpeg iproute2 util-linux ;;
      dnf)
        # Red Hat and its relatives come with curl-minimal, which conflicts with curl.
        if ! has curl; then quiet dnf install -y curl; fi
        quiet dnf install -y ca-certificates tar python3 iproute util-linux
        if ! has ffmpeg; then
          # The repository for the video codec OpenH264 is often slow, and music does not need it.
          local without_video=(--disablerepo='*openh264*')
          # Red Hat and its relatives keep ffmpeg in EPEL, Fedora has it in its own repositories.
          if [[ ! -f /etc/fedora-release ]]; then
            quiet dnf install -y epel-release
            # EPEL needs the repository CodeReady Builder, which is switched off by default.
            without_video+=(--enablerepo=crb)
          fi
          dnf install -y "${without_video[@]}" ffmpeg-free >>"$LOG" 2>&1 || quiet dnf install -y ffmpeg-free
        fi ;;
      pacman) quiet pacman -S --needed --noconfirm ca-certificates curl tar python ffmpeg iproute2 util-linux ;;
      zypper)
        quiet zypper --non-interactive install ca-certificates curl tar python3 iproute2 util-linux
        if ! has ffmpeg; then quiet zypper --non-interactive install ffmpeg; fi ;;
    esac
  fi
  # slskd needs OpenSSL 3. Newer distributions have version 4 and keep the old one in a separate package.
  if [[ "$MANAGER" == dnf ]] && [[ "$(ldconfig -p)" != *"libssl.so.3 "* ]]; then quiet dnf install -y openssl3-libs; fi
  if ! has ffmpeg || ! has ffprobe; then die "ffmpeg is missing, please install it with your package manager"; fi
  python3 -c 'import sys, sqlite3; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || die "Python 3.9 or newer is needed"
}

check_ports() {
  local port owner ports=(4533 4534 5030)
  if [[ -f "$CONF" ]]; then return; fi
  case "$ACCESS" in
    public) ports+=(80 443) ;;
    lan) ports+=("$HTTP_PORT") ;;
    *) ports+=("$INNER_PORT") ;;
  esac
  has ss || return 0
  for port in "${ports[@]}"; do
    if [[ -n "$(ss -Hltn "sport = :$port")" ]]; then
      owner="$(ss -Hltnp "sport = :$port" | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | head -n 1)"
      die "port $port is already used by ${owner:-another program}. Stop it first$([[ "$ACCESS" == lan && "$port" == "$HTTP_PORT" ]] && echo ", or choose another one with --port")."
    fi
  done
}

detect_address() {
  case "$ACCESS" in
    lan) IP="$(local_address)"; URL="http://${IP:-localhost}"; [[ "$HTTP_PORT" == 80 ]] || URL+=":$HTTP_PORT" ;;
    cloudflare) URL="https://$DOMAIN" ;;
    tailscale|funnel) URL="" ;;  # known after Tailscale has started
    public)
      if [[ -z "$DOMAIN" && -z "$IP" ]]; then
        IP="$(local_address)"
        if [[ -z "$IP" ]] || private_address "$IP"; then
          # Behind NAT: ask an outside service for the public address.
          IP="$(curl -4fsS --max-time 10 https://api.ipify.org || true)"
        fi
        [[ "$IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "could not detect the public IPv4 address, please pass --ip"
      fi
      URL="https://${DOMAIN:-$IP}" ;;
  esac
}

# --- Files ---------------------------------------------------------------------------

get_source() {
  # When piped from curl the other files are missing, so fetch the repository.
  SOURCE="$(realpath -m "$(dirname "${BASH_SOURCE[0]:-$0}")")"
  if [[ -f "$SOURCE/app/songwell.py" && -f "$SOURCE/versions.env" ]]; then return; fi
  SOURCE="$WORK/source"
  mkdir -p "$SOURCE"
  curl -fsSL --retry 3 "https://github.com/$REPO/archive/$REF.tar.gz" | tar -xz -C "$SOURCE" --strip-components=1 \
    || die "could not download $REPO from GitHub"
}

download() { # name, version, checksum, address
  local name="$1" version="$2" sum="$3" url="$4" file="$WORK/$1"
  if [[ -f "$APP_DIR/versions/$name" && "$(<"$APP_DIR/versions/$name")" == "$version" ]]; then return 1; fi
  echo "    $name $version"
  curl -fsSL --retry 3 -o "$file" "$url" || die "could not download $url"
  echo "$sum  $file" | sha256sum -c --status || die "the checksum of $name is wrong, so it was not installed"
}

installed() { echo "$2" >"$APP_DIR/versions/$1"; }

install_components() {
  # shellcheck source=versions.env disable=SC1091
  . "$SOURCE/versions.env"
  local github=https://github.com sum slskd_arch cloudflared_arch qjs_arch ytdlp_arch
  install -d -m 755 "$APP_DIR" "$APP_DIR"/{bin,versions}
  case "$ARCH" in
    amd64) slskd_arch=x64 cloudflared_arch=amd64 qjs_arch=x86_64 ytdlp_arch='' ;;
    arm64) slskd_arch=arm64 cloudflared_arch=arm64 qjs_arch=aarch64 ytdlp_arch=_aarch64 ;;
    armv7) slskd_arch=arm cloudflared_arch=armhf qjs_arch=armv7 ytdlp_arch=_armv7l ;;
  esac
  sum="NAVIDROME_SHA256_$ARCH"
  if download navidrome "$NAVIDROME_VERSION" "${!sum}" "$github/navidrome/navidrome/releases/download/v$NAVIDROME_VERSION/navidrome_${NAVIDROME_VERSION}_linux_$ARCH.tar.gz"; then
    mkdir -p "$WORK/nd"
    tar -xzf "$WORK/navidrome" -C "$WORK/nd" --no-same-owner
    install -m 755 "$WORK/nd/navidrome" "$APP_DIR/bin/navidrome"
    installed navidrome "$NAVIDROME_VERSION"
  fi
  sum="CADDY_SHA256_$ARCH"
  if download caddy "$CADDY_VERSION" "${!sum}" "$github/caddyserver/caddy/releases/download/v$CADDY_VERSION/caddy_${CADDY_VERSION}_linux_$ARCH.tar.gz"; then
    mkdir -p "$WORK/cd"
    tar -xzf "$WORK/caddy" -C "$WORK/cd" --no-same-owner
    install -m 755 "$WORK/cd/caddy" "$APP_DIR/bin/caddy"
    installed caddy "$CADDY_VERSION"
  fi
  sum="SLSKD_SHA256_$ARCH"
  if download slskd "$SLSKD_VERSION" "${!sum}" "$github/slskd/slskd/releases/download/$SLSKD_VERSION/slskd-$SLSKD_VERSION-linux-$slskd_arch.zip"; then
    python3 -I -m zipfile -e "$WORK/slskd" "$WORK/sd"
    rm -rf "$APP_DIR/slskd"
    cp -R "$WORK/sd" "$APP_DIR/slskd"
    chmod -R u=rwX,go=rX "$APP_DIR/slskd"
    chmod 755 "$APP_DIR/slskd/slskd"
    installed slskd "$SLSKD_VERSION"
  fi
  sum="QJS_SHA256_$ARCH"
  if download qjs "$QJS_VERSION" "${!sum}" "$github/quickjs-ng/quickjs/releases/download/v$QJS_VERSION/qjs-linux-$qjs_arch"; then
    install -m 755 "$WORK/qjs" "$APP_DIR/bin/qjs"
    installed qjs "$QJS_VERSION"
  fi
  # yt-dlp updates itself every night, so it may be newer than the version here.
  local current=""
  if [[ -f "$APP_DIR/versions/yt-dlp" ]]; then current="$(<"$APP_DIR/versions/yt-dlp")"; fi
  if [[ "$(printf '%s\n' "$current" "$YTDLP_VERSION" | sort -V | tail -n 1)" != "$current" ]]; then
    sum="YTDLP_SHA256_$ARCH"
    download yt-dlp "$YTDLP_VERSION" "${!sum}" "$github/yt-dlp/yt-dlp/releases/download/$YTDLP_VERSION/yt-dlp_linux$ytdlp_arch.zip"
    python3 -I "$SOURCE/app/update_ytdlp.py" "$WORK/yt-dlp" "$YTDLP_VERSION" "$APP_DIR"
  fi
  if [[ "$ACCESS" == cloudflare ]]; then
    sum="CLOUDFLARED_SHA256_$ARCH"
    if download cloudflared "$CLOUDFLARED_VERSION" "${!sum}" "$github/cloudflare/cloudflared/releases/download/$CLOUDFLARED_VERSION/cloudflared-linux-$cloudflared_arch"; then
      install -m 755 "$WORK/cloudflared" "$APP_DIR/bin/cloudflared"
      installed cloudflared "$CLOUDFLARED_VERSION"
    fi
  fi
}

install_app() {
  rm -rf "$APP_DIR/app"
  install -d -m 755 "$APP_DIR/app/static"
  install -m 644 "$SOURCE"/app/*.py "$APP_DIR/app/"
  install -m 644 "$SOURCE"/app/static/* "$APP_DIR/app/static/"
  # A copy of the installer changes settings later on without downloading anything.
  if [[ "$SOURCE" != "$APP_DIR/setup" ]]; then
    rm -rf "$APP_DIR/setup"
    install -d -m 755 "$APP_DIR/setup"
    cp -R "$SOURCE"/{app,install.sh,uninstall.sh,songwell,versions.env} "$APP_DIR/setup/"
    rm -rf "$APP_DIR/setup/app/__pycache__"
  fi
  install -m 755 "$SOURCE/songwell" /usr/local/bin/songwell
  if has restorecon; then restorecon -RF "$APP_DIR" /usr/local/bin/songwell >>"$LOG" 2>&1 || true; fi
}

create_users_and_folders() {
  local user
  for user in songwell songwell-p2p; do
    id "$user" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell "$(command -v nologin || echo /bin/false)" "$user"
  done
  # slskd is the only part that talks to strangers. It can read the music, but write only to the download folder.
  usermod -aG songwell songwell-p2p
  install -d -m 755 /srv/songwell
  install -d -o songwell-p2p -g songwell -m 2770 /srv/songwell/incoming /srv/songwell/incoming/{incomplete,downloads}
  install -d -o songwell -g songwell -m 2750 "$STATE_DIR"
  install -d -o songwell -g songwell -m 700 "$STATE_DIR/navidrome"
  install -d -o songwell-p2p -g songwell-p2p -m 700 /var/lib/songwell-p2p
  if [[ ! -d "$MUSIC_DIR" ]]; then
    install -d -o songwell -g songwell -m 2755 "$MUSIC_DIR"
  elif ! runuser -u songwell -- test -w "$MUSIC_DIR"; then
    warn "the user 'songwell' cannot write to $MUSIC_DIR, so new music cannot be added. One way to allow it:
         setfacl -R -m u:songwell:rwX -m d:u:songwell:rwX $MUSIC_DIR"
  fi
}

random() { python3 -c 'import secrets, sys; print(secrets.token_urlsafe(int(sys.argv[1])))' "$1"; }

write_configuration() {
  install -d -m 700 "$CONF_DIR"
  (umask 077; declare -p ACCESS DOMAIN IP EMAIL TLS HTTP_PORT ADMIN_USER MUSIC_DIR URL | sed 's/^declare -- //' >"$CONF")
  if [[ ! -f "$CREDENTIALS" ]]; then
    (umask 077; printf '%s\n%s\n' "$ADMIN_USER" "$(random 12)" >"$CREDENTIALS")
  fi
  local NAVIDROME_PASSWORD="" SLSKD_API_KEY=""
  # shellcheck disable=SC1091
  if [[ -f "$CONF_DIR/songwell.env" ]]; then . "$CONF_DIR/songwell.env"; fi
  (umask 077; cat >"$CONF_DIR/songwell.env" <<ENV
NAVIDROME_USER=songwell
NAVIDROME_PASSWORD=${NAVIDROME_PASSWORD:-$(random 24)}
SLSKD_API_KEY=${SLSKD_API_KEY:-$(random 32)}
MUSIC_DIR=$MUSIC_DIR
INCOMING_DIR=/srv/songwell/incoming
STATE_DIR=$STATE_DIR
SLSKD_CONFIG=$STATE_DIR/slskd.yml
ENV
  )
  if [[ -n "$CLOUDFLARE_TOKEN" ]]; then
    (umask 077; echo "TUNNEL_TOKEN=$CLOUDFLARE_TOKEN" >"$CONF_DIR/tunnel.env")
  fi
  if [[ ! -f "$CONF_DIR/navidrome.toml" ]]; then
    cat >"$CONF_DIR/navidrome.toml" <<'TOML'
# Settings of Navidrome, see https://www.navidrome.org/docs/usage/configuration-options/
# This file is yours: the installer does not change it again. Restart with: songwell restart
EnableInsightsCollector = false
DefaultDownsamplingFormat = "opus"
TranscodingCacheSize = "1GB"
ImageCacheSize = "500MB"

[Scanner]
Schedule = "@every 6h"

[Backup]
Path = "/var/lib/songwell/navidrome/backup"
Schedule = "0 4 * * *"
Count = 7
TOML
  fi
  # The configuration folder is closed for other users, so the service gets its own copy.
  install -o songwell -g songwell -m 640 "$CONF_DIR/navidrome.toml" "$STATE_DIR/navidrome.toml"

  local options=()
  if [[ -n "$SHARE" ]]; then options+=(--share "$SHARE"); fi
  if [[ -n "$SOULSEEK_USER" ]]; then options+=(--username "$SOULSEEK_USER"); fi
  as_songwell python3 "$APP_DIR/app/songwell.py" soulseek "${options[@]}" <<<"${SOULSEEK_PASSWORD:-}" \
    || die "the Soulseek settings were not accepted"
}

as_songwell() {
  (set -a
   # shellcheck disable=SC1091
   . "$CONF_DIR/songwell.env"
   cd / && exec runuser -u songwell -- "$@")
}

# --- Services ---------------------------------------------------------------------------

write_unit() { # name; the unit comes from standard input
  { cat; cat <<'UNIT'
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK

[Install]
WantedBy=multi-user.target
UNIT
  } >"$UNITS/$1.service"
}

write_units() {
  write_unit songwell-navidrome <<UNIT
[Unit]
Description=Navidrome music server (Songwell)
After=network-online.target
Wants=network-online.target
RequiresMountsFor=$MUSIC_DIR

[Service]
User=songwell
Group=songwell
UMask=0027
Environment=ND_MUSICFOLDER=$MUSIC_DIR ND_DATAFOLDER=$STATE_DIR/navidrome ND_ADDRESS=127.0.0.1 ND_PORT=4533
Environment=ND_CONFIGFILE=$STATE_DIR/navidrome.toml
ExecStart=$APP_DIR/bin/navidrome
WorkingDirectory=$STATE_DIR/navidrome
ReadWritePaths=$STATE_DIR
CapabilityBoundingSet=
UNIT
  write_unit songwell-slskd <<UNIT
[Unit]
Description=slskd Soulseek client (Songwell)
After=network-online.target
Wants=network-online.target
RequiresMountsFor=$MUSIC_DIR

[Service]
User=songwell-p2p
Group=songwell
UMask=0007
Environment=SLSKD_APP_DIR=/var/lib/songwell-p2p SLSKD_CONFIG=$STATE_DIR/slskd.yml
Environment=HOME=/var/lib/songwell-p2p DOTNET_BUNDLE_EXTRACT_BASE_DIR=/var/lib/songwell-p2p/runtime
Environment=DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
ExecStart=$APP_DIR/slskd/slskd
WorkingDirectory=/var/lib/songwell-p2p
ReadWritePaths=/var/lib/songwell-p2p /srv/songwell/incoming
CapabilityBoundingSet=
UNIT
  write_unit songwell <<UNIT
[Unit]
Description=Songwell
After=network-online.target songwell-navidrome.service songwell-slskd.service
Wants=network-online.target
RequiresMountsFor=$MUSIC_DIR

[Service]
User=songwell
Group=songwell
UMask=0022
EnvironmentFile=$CONF_DIR/songwell.env
ExecStart=$(command -v python3) $APP_DIR/app/songwell.py
ReadWritePaths=$STATE_DIR $MUSIC_DIR /srv/songwell/incoming
CapabilityBoundingSet=
UNIT
  write_unit songwell-caddy <<UNIT
[Unit]
Description=Caddy web server (Songwell)
After=network-online.target
Wants=network-online.target

[Service]
DynamicUser=yes
StateDirectory=songwell-caddy
Environment=XDG_DATA_HOME=/var/lib/songwell-caddy XDG_CONFIG_HOME=/var/lib/songwell-caddy HOME=/var/lib/songwell-caddy
ExecStart=$APP_DIR/bin/caddy run --config $APP_DIR/Caddyfile --adapter caddyfile
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
UNIT
  # YouTube changes often, and an old yt-dlp stops working after some weeks.
  cat >"$UNITS/songwell-ytdlp.service" <<UNIT
[Unit]
Description=Update yt-dlp (Songwell)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$(command -v python3) -I $APP_DIR/app/update_ytdlp.py
ProtectSystem=strict
ReadWritePaths=$APP_DIR
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
UNIT
  cat >"$UNITS/songwell-ytdlp.timer" <<'UNIT'
[Unit]
Description=Update yt-dlp every night (Songwell)

[Timer]
OnCalendar=*-*-* 04:30
RandomizedDelaySec=2h
Persistent=yes

[Install]
WantedBy=timers.target
UNIT
  if [[ "$ACCESS" == cloudflare ]]; then
    write_unit songwell-tunnel <<UNIT
[Unit]
Description=Cloudflare Tunnel (Songwell)
After=network-online.target songwell-caddy.service
Wants=network-online.target

[Service]
DynamicUser=yes
EnvironmentFile=$CONF_DIR/tunnel.env
ExecStart=$APP_DIR/bin/cloudflared tunnel --no-autoupdate run
CapabilityBoundingSet=
UNIT
  elif [[ -f "$UNITS/songwell-tunnel.service" ]]; then
    systemctl disable --now songwell-tunnel >>"$LOG" 2>&1 || true
    rm -f "$UNITS/songwell-tunnel.service"
  fi
  systemctl daemon-reload
}

write_caddyfile() {
  local site tls="" global=""
  case "$ACCESS" in
    lan) site="http://:$HTTP_PORT" ;;
    public)
      site="https://${DOMAIN:-$IP}"
      if [[ "$TLS" == internal ]]; then
        tls=$'\ttls internal\n'
      elif [[ -n "$DOMAIN" ]]; then
        tls=$'\ttls {\n\t\tissuer acme\n\t\tissuer internal\n\t}\n'
      else
        # Let's Encrypt issues certificates for IP addresses only with the short-lived profile (about 6 days).
        tls=$'\ttls {\n\t\tissuer acme {\n\t\t\tprofile shortlived\n\t\t}\n\t\tissuer internal\n\t}\n'
      fi
      if [[ -n "$EMAIL" ]]; then global+=$'\temail '"$EMAIL"$'\n'; fi
      # Browsers send no server name when they open a bare IP address.
      if [[ -z "$DOMAIN" ]]; then global+=$'\tdefault_sni '"$IP"$'\n'; fi ;;
    *)
      # The tunnel runs on this machine and tells who the visitor is.
      site="http://:$INNER_PORT"
      tls=$'\tbind 127.0.0.1\n'
      global+=$'\tservers {\n\t\ttrusted_proxies static 127.0.0.1/8\n\t\tclient_ip_headers Cf-Connecting-Ip X-Forwarded-For\n\t}\n' ;;
  esac
  cat >"$APP_DIR/Caddyfile" <<CADDY
# Written by the Songwell installer: changes are overwritten.
{
	admin off
	skip_install_trust
$global}

(headers) {
	header_up X-Forwarded-For {client_ip}
	header_up X-Real-IP {client_ip}
}

$site {
$tls
	# Songs and covers that are in the library go straight to Navidrome.
	@library \`path('/rest/stream*', '/rest/download*', '/rest/getCoverArt*') && {http.request.uri.query.id} != "" && !{http.request.uri.query.id}.startsWith("sw-")\`
	handle @library {
		reverse_proxy 127.0.0.1:4533 {
			import headers
		}
	}
	# If Songwell itself is down, apps can still use the library.
	handle /rest/* {
		reverse_proxy 127.0.0.1:4534 127.0.0.1:4533 {
			import headers
			lb_policy first
			lb_try_duration 2s
			fail_duration 5s
			flush_interval -1
		}
	}
	redir /well /well/
	handle /well/* {
		reverse_proxy 127.0.0.1:4534 {
			import headers
		}
	}
	handle {
		reverse_proxy 127.0.0.1:4533 {
			import headers
		}
	}
}
CADDY
  chmod 644 "$APP_DIR/Caddyfile"
  quiet env HOME="$WORK/check" XDG_DATA_HOME="$WORK/check" XDG_CONFIG_HOME="$WORK/check" "$APP_DIR/bin/caddy" validate --config "$APP_DIR/Caddyfile" --adapter caddyfile
}

start_services() {
  local user password
  # Navidrome gets its administrator before anything can be reached from outside.
  quiet systemctl enable songwell-navidrome songwell-slskd songwell songwell-caddy
  quiet systemctl restart songwell-navidrome
  { read -r user; read -r password; } <"$CREDENTIALS"
  (set -a
   # shellcheck disable=SC1091
   . "$CONF_DIR/songwell.env"
   ADMIN_USER="$user" ADMIN_PASSWORD="$password" python3 -B "$APP_DIR/app/provision.py") || die "setting up Navidrome failed"
  quiet systemctl restart songwell-slskd songwell songwell-caddy
  quiet systemctl enable --now songwell-ytdlp.timer
  if [[ "$ACCESS" == cloudflare ]]; then
    quiet systemctl enable songwell-tunnel
    quiet systemctl restart songwell-tunnel
  fi
}

open_firewall() {
  local ports=(50300/tcp) port
  case "$ACCESS" in
    public) ports+=(80/tcp 443/tcp 443/udp) ;;
    lan) ports+=("$HTTP_PORT/tcp") ;;
  esac
  if has ufw && [[ "$(ufw status)" == *"Status: active"* ]]; then
    for port in "${ports[@]}"; do quiet ufw allow "$port"; done
  elif has firewall-cmd && firewall-cmd --state >/dev/null 2>&1; then
    for port in "${ports[@]}"; do quiet firewall-cmd --permanent --add-port="$port"; done
    quiet firewall-cmd --reload
  fi
}

setup_tailscale() {
  if ! has tailscale; then
    echo "    Installing Tailscale with its official installer"
    curl -fsSL --retry 3 https://tailscale.com/install.sh -o "$WORK/tailscale.sh"
    quiet sh "$WORK/tailscale.sh"
  fi
  quiet systemctl enable --now tailscaled
  if ! tailscale status >/dev/null 2>&1; then
    tailscale up ${TAILSCALE_KEY:+--auth-key="$TAILSCALE_KEY"} || die "Tailscale could not sign in"
  fi
  tailscale funnel reset >>"$LOG" 2>&1 || true
  # These commands print a link if HTTPS or Funnel still has to be allowed in the Tailscale account.
  if [[ "$ACCESS" == funnel ]]; then
    tailscale funnel --bg "http://127.0.0.1:$INNER_PORT" || die "Tailscale Funnel could not be started"
  else
    tailscale serve --bg "http://127.0.0.1:$INNER_PORT" || die "Tailscale Serve could not be started"
  fi
  URL="https://$(tailscale status --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
  sed -i "s|^URL=.*|URL=\"$URL\"|" "$CONF"
}

check_result() {
  local i target service flags=()
  for service in songwell-navidrome songwell-slskd songwell songwell-caddy; do
    systemctl is-active --quiet "$service" || warn "$service is not running, see: journalctl -u $service"
  done
  case "$ACCESS" in
    public) target="$URL/ping"; flags=(--connect-to "::127.0.0.1:") ;;
    lan) target="http://127.0.0.1:$HTTP_PORT/ping" ;;
    *) target="http://127.0.0.1:$INNER_PORT/ping" ;;
  esac
  for ((i = 0; i < 45; i++)); do
    if curl -fsS -o /dev/null --max-time 5 "${flags[@]}" "$target" 2>/dev/null; then return; fi
    if [[ "$ACCESS" == public ]] && { ((i >= 20)) || [[ "$TLS" == internal ]]; }; then
      if curl -kfsS -o /dev/null --max-time 5 "${flags[@]}" "$target" 2>/dev/null; then
        [[ "$TLS" == internal ]] || warn "no public certificate yet (is port 80 reachable from the internet?). A self-signed one is used, which most apps refuse. After fixing the cause, run: songwell setup. Details: songwell logs caddy"
        return
      fi
    fi
    sleep 2
  done
  warn "the server is not answering yet, see: songwell logs"
}

main() {
  read_options "$@"
  ((EUID == 0)) || die "please run this as root (sudo)"
  check_system
  umask 022
  (umask 077; : >"$LOG")
  if ((ASK)) && { : </dev/tty; } 2>/dev/null; then ask_questions; fi
  if [[ -z "$ACCESS" ]]; then
    ACCESS=lan
    if [[ -n "$DOMAIN$IP" ]] || { [[ -n "$(local_address)" ]] && ! private_address "$(local_address)"; }; then ACCESS=public; fi
  fi
  check_options
  if [[ -n "$SOULSEEK_USER" ]]; then ask_password; fi
  check_ports
  WORK="$(mktemp -d)"
  trap 'rm -rf "$WORK"' EXIT

  say "Installing basic tools"
  install_packages
  detect_address
  get_source
  say "Downloading Navidrome, slskd, yt-dlp and Caddy"
  install_components
  say "Setting everything up"
  install_app
  create_users_and_folders
  write_configuration
  write_units
  write_caddyfile
  open_firewall
  start_services
  if [[ "$ACCESS" == tailscale || "$ACCESS" == funnel ]]; then
    say "Connecting Tailscale"
    setup_tailscale
  fi
  check_result
  say "Done"
  songwell info
}

# The braces make bash read the whole file first, which matters for "curl | bash".
{ main "$@"; exit; }
