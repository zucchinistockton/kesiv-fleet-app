#!/bin/bash
# trial-address.sh open    give the console a web address (https) without a domain of your own
# trial-address.sh close   back to loopback and the SSH tunnel
# trial-address.sh show    print the address
#
# For trying out: a Cloudflare quick tunnel. No account, no token and no open port; the console
# dials out. The name is random, changes when the tunnel restarts, and is then sent by Telegram.
# Everybody who knows it reaches the sign-in page. The lasting way is a name of your own (ADR-013).
set -euo pipefail
env=/etc/kesiv-fleet/env
program=/usr/local/bin/cloudflared
version=2026.12.2
sha=758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2
unit=kesiv-fleet-address.service
log=/run/kesiv-fleet-address/log

put() { sed -i "/^$1=/d" "$env"; echo "$1=$2" >> "$env"; }
here() { use http://localhost:8080 localhost,127.0.0.1 false; }
use() { # <public url> <host names> <cookies only over https>
  grep -qxF "FLEET_PUBLIC_URL=$1" "$env" && return
  put FLEET_PUBLIC_URL "$1"; put FLEET_ALLOWED_HOSTS "$2"; put FLEET_COOKIE_SECURE "$3"
  systemctl restart kesiv-fleet
  /opt/kesiv-fleet/current/deploy/healthy.sh
}

case "${1:-}" in
  open)
    if ! echo "$sha  $program" | sha256sum -c --quiet 2>/dev/null; then
      new=$(mktemp)
      curl -fsSLo "$new" "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-linux-amd64"
      echo "$sha  $new" | sha256sum -c --quiet
      install -m 755 "$new" "$program"
      rm "$new"
    fi
    systemctl enable -q "$unit"
    # Waits until the address answers, see "started".
    systemctl restart "$unit" || { echo "Not yet. It goes on trying and sends the address by Telegram." >&2; exit 1; }
    "$0" show ;;
  started) # run by the unit after every start of the tunnel
    for _ in $(seq 40); do
      name=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "$log" | grep -v '//api\.' | head -1 || true)
      [ -n "$name" ] && break
      sleep 1
    done
    [ -n "${name:-}" ] || { here; echo "Cloudflare gave no address." >&2; exit 1; }
    # Sometimes the name is never published. The console refuses the unknown name with 400, and
    # that is enough: the request arrived. 530 comes from Cloudflare: no tunnel behind this name.
    for _ in $(seq 24); do
      code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$name/" || true)
      case "$code" in 200 | 400) break ;; esac
      sleep 5
    done
    case "$code" in 200 | 400) ;; *) here; echo "$name does not answer ($code)." >&2; exit 1 ;; esac
    use "$name" "${name#https://},localhost,127.0.0.1" true
    fleetctl tell-address || echo "The new address was not sent by Telegram." >&2 ;;
  close)
    systemctl disable -q --now "$unit"
    here
    echo "Closed. The console is reachable through the SSH tunnel only." ;;
  show) systemctl is-active -q "$unit" && sed -n 's/^FLEET_PUBLIC_URL=//p' "$env" ;;
  *) sed -n '2,8s/^# //p' "$0" >&2; exit 2 ;;
esac
