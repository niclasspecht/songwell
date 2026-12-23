#!/usr/bin/env bash
# Checks an installed server from the outside. Run as root: bash tests/installed.sh
set -euo pipefail
# shellcheck disable=SC1091
. /etc/songwell/install.conf
{ read -r user; read -r password; } </etc/songwell/credentials
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail() { echo "FAILED: $*" >&2; exit 1; }

get() { # path, expected status, expected content
  local status
  for _ in {1..20}; do
    status="$(curl -ks -o "$work/out" -w '%{http_code}' --connect-to '::127.0.0.1:' -b "$work/jar" "$URL$1" || true)"
    if [[ "$status" == "$2" ]] && grep -q -- "$3" "$work/out"; then echo "ok   ${1%%\?*}"; return; fi
    sleep 1
  done
  head -c 500 "$work/out" >&2
  fail "$1 answered $status, expected $2 with '$3'"
}

login="u=$user&p=$password&v=1.16.1&c=test&f=json"
get /app/ 200 Navidrome
get /well/ 200 Songwell
get /well/api/status 401 'sign in'
get "/rest/ping?$login" 200 '"ok"'
get "/rest/search3?$login&query=nothing" 200 searchResult3
get "/rest/ping?u=$user&p=wrong&v=1.16.1&c=test&f=json" 200 '"failed"'
get "/rest/getAlbum?u=$user&p=wrong&v=1.16.1&c=test&f=json&id=sw-al-1" 200 '"failed"'
curl -ks -o /dev/null -c "$work/jar" --connect-to '::127.0.0.1:' -H 'Content-Type: application/json' \
  -d "{\"username\":\"$user\",\"password\":\"$password\"}" "$URL/well/api/login"
# Cookies of the test client belong to the address, not to 127.0.0.1.
get /well/api/status 200 '"admin": true'

for service in songwell-navidrome songwell-slskd songwell songwell-caddy; do
  systemctl is-active --quiet "$service" || fail "$service is not running"
done
for port in 4533 4534 5030; do
  # shellcheck disable=SC2143
  [[ -z "$(ss -Hltn "sport = :$port" | grep -v 127.0.0.1)" ]] || fail "port $port is reachable from outside"
done
! runuser -u nobody -- cat /etc/songwell/songwell.env 2>/dev/null || fail "everybody can read the secrets"
! runuser -u songwell-p2p -- ls /var/lib/songwell/navidrome 2>/dev/null || fail "slskd can read the accounts"
runuser -u songwell-p2p -- ls "$MUSIC_DIR" >/dev/null || fail "slskd cannot read the music"
! runuser -u songwell-p2p -- touch "$MUSIC_DIR/x" 2>/dev/null || fail "slskd can write to the music"
echo "All good."
