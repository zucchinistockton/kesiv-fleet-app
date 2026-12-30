#!/bin/bash
# agent-port.sh open <address:port>   start the listener for node agents; servers dial that address
# agent-port.sh close                 stop it again
# agent-port.sh refresh               let in the addresses of connected servers (every 15 seconds)
#
# This is the part inside the container. The host passes the port on only after
# deploy/host/agent-port.sh, which needs the owner's decision.
set -euo pipefail
env=/etc/kesiv-fleet/env
table="inet kesiv_isolate"
sql() { (cd / && runuser -u postgres -- psql -qXAt -v ON_ERROR_STOP=1 -d kesiv_fleet -c "$1"); }
address() { sed -i '/^FLEET_AGENT_ADDRESS=/d' "$env"; [ -z "$1" ] || echo "FLEET_AGENT_ADDRESS=$1" >> "$env"; systemctl restart kesiv-fleet; /opt/kesiv-fleet/current/deploy/healthy.sh; }

case "${1:-}" in
  open)
    [[ ${2:-} =~ ^[A-Za-z0-9.-]+:[0-9]{1,5}$ ]] || { sed -n '2,4s/^# //p' "$0" >&2; exit 2; }
    address "$2"
    systemctl enable -q --now kesiv-fleet-agents.service kesiv-fleet-door.timer
    echo "The listener runs. Connect a server in the console, on its page." ;;
  close)
    systemctl disable -q --now kesiv-fleet-agents.service kesiv-fleet-door.timer
    address ""
    if nft list set inet kesiv_isolate nodes4 >/dev/null 2>&1; then
      nft "flush set $table nodes4; flush set $table nodes6"
    fi
    echo "Closed. Containers on the servers keep running." ;;
  refresh)
    # The database holds only checked addresses (type inet).
    found=$(sql "SELECT DISTINCT host(i.ip) FROM server_ips i JOIN nodes n ON n.server_id = i.server_id
                 WHERE n.revoked_at IS NULL")
    list() { paste -sd, <<<"$1"; }
    v4=$(grep -v : <<<"$found" || true) v6=$(grep : <<<"$found" || true)
    { echo "flush set $table nodes4"; [ -z "$v4" ] || echo "add element $table nodes4 { $(list "$v4") }"
      echo "flush set $table nodes6"; [ -z "$v6" ] || echo "add element $table nodes6 { $(list "$v6") }"; } | nft -f - ;;
  *) sed -n '2,4s/^# //p' "$0" >&2; exit 2 ;;
esac
