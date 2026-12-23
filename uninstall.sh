#!/usr/bin/env bash
# Removes Songwell. The music is never deleted. With --purge accounts, playlists and settings are deleted as well.
set -euo pipefail

((EUID == 0)) || { echo "Please run this as root (sudo)." >&2; exit 1; }
[[ -f /etc/songwell/install.conf ]] || { echo "Songwell is not installed." >&2; exit 1; }
MUSIC_DIR="" ACCESS=""
# shellcheck disable=SC1091
. /etc/songwell/install.conf

purge=0 yes=0
for option in "$@"; do
  case "$option" in
    --purge) purge=1 ;;
    --yes) yes=1 ;;
    *) echo "Usage: songwell uninstall [--purge] [--yes]" >&2; exit 1 ;;
  esac
done
if ((!yes)); then
  if ((purge)); then echo "This deletes all accounts, playlists and play counts. Your music in $MUSIC_DIR stays."
  else echo "This removes the programs. Accounts, playlists and your music stay, so you can install Songwell again."; fi
  read -r -p "Continue? (yes/no) " answer </dev/tty
  [[ "$answer" == yes ]] || { echo "Cancelled."; exit 1; }
fi

if [[ "$ACCESS" == tailscale || "$ACCESS" == funnel ]] && command -v tailscale >/dev/null; then
  tailscale serve reset || true
  tailscale funnel reset || true
fi
for service in songwell-tunnel songwell-caddy songwell songwell-slskd songwell-navidrome; do
  systemctl disable --now "$service" 2>/dev/null || true
  rm -f "/etc/systemd/system/$service.service"
done
systemctl disable --now songwell-ytdlp.timer 2>/dev/null || true
rm -f /etc/systemd/system/songwell-ytdlp.{service,timer}
systemctl daemon-reload
rm -rf /opt/songwell /usr/local/bin/songwell /srv/songwell/incoming /var/log/songwell-install.log
if ((purge)); then
  rm -rf /etc/songwell /var/lib/songwell /var/lib/songwell-p2p /var/lib/songwell-caddy /var/lib/private/songwell-caddy
  userdel songwell-p2p 2>/dev/null || true
  userdel songwell 2>/dev/null || true
  rmdir "$MUSIC_DIR" /srv/songwell 2>/dev/null || true  # only if they are empty
  echo "Songwell was removed."
else
  echo "Songwell was removed. Accounts and settings are still in /etc/songwell and /var/lib/songwell."
fi
if [[ -d "$MUSIC_DIR" ]]; then echo "Your music is still in $MUSIC_DIR."; fi
echo "ffmpeg, Tailscale and open firewall ports were left as they are."
