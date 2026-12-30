#!/bin/bash
# Create the controller container if needed, then install a release in it.
#   [FLEET_HOST=myhost] deploy/host/deploy.sh out/kesiv-fleet-<version>.tar.gz
# Runs on the server itself or, with FLEET_HOST, from another machine over SSH. The console is
# reachable on the server's loopback only (127.0.0.1:8080); use an SSH tunnel.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
tarball=${1:?usage: $0 <release.tar.gz>}
port=${FLEET_PORT:-8080}
[ ! -e "$tarball.sha256" ] || (cd "$(dirname "$tarball")" && sha256sum -c --quiet "$(basename "$tarball").sha256")
# shellcheck source=deploy/host/lib.sh
. "$here/lib.sh"
trap hang_up EXIT

if ! ct info "$name" >/dev/null 2>&1 </dev/null; then
  echo "==> container $name${host:+ on $host}"
  words=$(placement)
  mapfile -t place <<<"$words"
  [ -n "$words" ] || place=()
  ct init "${FLEET_IMAGE:-$default_image}" "$name" "${place[@]}" -c limits.memory="${FLEET_MEMORY:-768MiB}" \
    -c limits.cpu="${FLEET_CPU:-2}" -c limits.processes=400 -c boot.autostart=true \
    -c user.purpose="Kesiv Fleet controller" </dev/null >/dev/null
  ct config device add "$name" console proxy listen="tcp:127.0.0.1:$port" connect=tcp:127.0.0.1:8000 </dev/null >/dev/null
  # A volume of its own, so that deleting the container does not delete the backups.
  pool=$(ct config device get "$name" root pool </dev/null 2>/dev/null || ct profile device get default root pool </dev/null)
  ct storage volume show "$pool" "$name-backups" >/dev/null 2>&1 </dev/null ||
    ct storage volume create "$pool" "$name-backups" </dev/null >/dev/null
  ct config device add "$name" backups disk pool="$pool" source="$name-backups" path=/var/backups/kesiv-fleet </dev/null >/dev/null
fi
ct start "$name" 2>/dev/null </dev/null || true
ct exec "$name" -- cloud-init status --wait >/dev/null 2>&1 </dev/null || true
online "$name"

# An SSH server from the image could be reached by other containers on the bridge; "exec" is enough.
ct exec "$name" -- systemctl disable --now ssh.socket ssh.service >/dev/null 2>&1 </dev/null || true

ct exec "$name" -- sh -c 'rm -rf /root/release && mkdir /root/release && tar xz --strip-components=1 -C /root/release' < "$tarball"
ct exec "$name" -- /root/release/deploy/host/isolate.sh </dev/null
ct exec "$name" -- /root/release/deploy/install.sh </dev/null
ct exec "$name" -- rm -rf /root/release </dev/null

echo
echo "On ${host:-this server}, fleetctl runs in the container:  $(basename "$runtime") exec $name -- fleetctl help"
