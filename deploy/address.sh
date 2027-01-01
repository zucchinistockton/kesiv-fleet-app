#!/bin/bash
# address.sh domain <name> < tunnel.json   serve the console at https://<name> (a name of your own)
# address.sh open                          a random address for trying out, without an account
# address.sh show                          print the address
# address.sh close                         back to loopback and the SSH tunnel
#
# Both go through a Cloudflare tunnel: the console dials out, no port is opened. Whoever knows the
# name reaches the sign-in page. "domain" wants the credentials file of a tunnel and a proxied
# CNAME <name> -> <tunnel id>.cfargotunnel.com; what the tunnel may reach is written here, so the
# Cloudflare account cannot change it. The random name changes at a restart and is sent by Telegram.
set -euo pipefail
etc=/etc/kesiv-fleet
env=$etc/env
program=/usr/local/bin/cloudflared
version=2026.12.2
sha=758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2
trial=kesiv-fleet-address.service
own=kesiv-fleet-domain.service
log=/run/kesiv-fleet-address/log

put() { sed -i "/^$1=/d" "$env"; echo "$1=$2" >> "$env"; }
here() { use http://localhost:8080 localhost,127.0.0.1 false; }
use() { # <public url> <host names> <cookies only over https>
  grep -qxF "FLEET_PUBLIC_URL=$1" "$env" && return
  put FLEET_PUBLIC_URL "$1"; put FLEET_ALLOWED_HOSTS "$2"; put FLEET_COOKIE_SECURE "$3"
  systemctl restart kesiv-fleet
  /opt/kesiv-fleet/current/deploy/healthy.sh
}
get_program() {
  echo "$sha  $program" | sha256sum -c --status 2>/dev/null && return
  local new
  new=$(mktemp)
  curl -fsSLo "$new" "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-linux-amd64"
  echo "$sha  $new" | sha256sum -c --quiet
  install -m 755 "$new" "$program"
  rm "$new"
}
# Wait for one of the given codes. 530 comes from Cloudflare itself: no tunnel behind the name.
answers() { # <url> <code>...
  local url=$1 code=
  shift
  for _ in $(seq 24); do
    code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$url" || true)
    [[ " $* " == *" $code "* ]] && return
    sleep 5
  done
  echo "$url does not answer ($code)." >&2
  return 1
}

case "${1:-}" in
  domain)
    name=${2:-}
    [[ $name =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { sed -n '2,5s/^# //p' "$0" >&2; exit 2; }
    get_program
    if [ ! -t 0 ]; then (umask 077; cat > "$etc/tunnel.new"); fi
    if [ -s "$etc/tunnel.new" ]; then mv "$etc/tunnel.new" "$etc/tunnel.json"; else rm -f "$etc/tunnel.new"; fi
    id=$(python3 -c 'import json, sys, uuid; print(uuid.UUID(json.load(open(sys.argv[1]))["TunnelID"]))' "$etc/tunnel.json")
    cat > "$etc/tunnel.yml" <<YAML
tunnel: $id
ingress:
  - hostname: $name
    service: http://127.0.0.1:8000
  - service: http_status:404
YAML
    systemctl disable -q --now "$trial"
    systemctl enable -q "$own"
    systemctl restart "$own"
    use "https://$name" "$name,localhost,127.0.0.1" true
    answers "https://$name/api/v1/health" 200 || { systemctl disable -q --now "$own"; here; exit 1; }
    echo "https://$name" ;;
  open)
    get_program
    systemctl disable -q --now "$own"
    systemctl enable -q "$trial"
    # Waits until the address answers, see "started".
    systemctl restart "$trial" || { echo "Not yet. It goes on trying and sends the address by Telegram." >&2; exit 1; }
    "$0" show ;;
  started) # run by the unit of the random address after every start
    for _ in $(seq 40); do
      url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$log" | grep -v '//api\.' | head -1 || true)
      [ -n "$url" ] && break
      sleep 1
    done
    [ -n "${url:-}" ] || { here; echo "Cloudflare gave no address." >&2; exit 1; }
    # Sometimes the name is never published. The console refuses the unknown name with 400, and
    # that is enough: the request arrived.
    answers "$url/" 200 400 || { here; exit 1; }
    use "$url" "${url#https://},localhost,127.0.0.1" true
    fleetctl tell-address || echo "The new address was not sent by Telegram." >&2 ;;
  close)
    systemctl disable -q --now "$trial" "$own"
    here
    echo "Closed. The console is reachable through the SSH tunnel only." ;;
  show) sed -n 's/^FLEET_PUBLIC_URL=//p' "$env" ;;
  *) sed -n '2,5s/^# //p' "$0" >&2; exit 2 ;;
esac
