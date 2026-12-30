#!/bin/bash
# Open or close the port that node agents dial, on the host of the controller container.
#   [FLEET_HOST=myhost] deploy/host/agent-port.sh open <public address> <port>
#   [FLEET_HOST=myhost] deploy/host/agent-port.sh close
#
# Opening makes the port reachable from the internet; inside the container only the addresses of
# connected servers get through. The console stays on loopback. Needs the owner's decision.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
# shellcheck source=deploy/host/lib.sh
. "$here/lib.sh"
trap hang_up EXIT
case "${1:-}" in
  open)
    ip=${2:?public address} port=${3:?port}
    inside=$(ct exec "$name" -- sh -c "ip -4 -o addr show scope global | awk '{ sub(/\/.*/, \"\", \$4); print \$4; exit }'" </dev/null)
    nic=$(ct config device list "$name" </dev/null | grep -x eth0)
    # "nat" keeps the address of the caller visible, which the filter inside needs. It wants a fixed
    # address for the container: the one it already has.
    ct config device set "$name" "$nic" ipv4.address "$inside" </dev/null
    ct config device add "$name" agents proxy nat=true listen="tcp:$ip:$port" connect="tcp:$inside:8443" </dev/null >/dev/null
    ct exec "$name" -- fleetctl agent-port open "$ip:$port" </dev/null ;;
  close)
    ct config device remove "$name" agents </dev/null >/dev/null || true
    ct exec "$name" -- fleetctl agent-port close </dev/null ;;
  *) sed -n '3,4s/^# //p' "$0" >&2; exit 2 ;;
esac
