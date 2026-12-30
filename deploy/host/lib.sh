# shellcheck shell=bash
# Sourced by deploy.sh and update.sh: where the containers run, and which program manages them.
#   FLEET_HOST     SSH name of that server; empty means this machine. Nothing is installed on it
#   FLEET_RUNTIME  incus or lxc; by default whichever is there, incus first
# shellcheck disable=SC2034 # used by the scripts that source this file
name=${FLEET_CONTAINER:-fleet}
host=${FLEET_HOST:-}
if [ -n "$host" ]; then
  mux=$(mktemp -d)
  # One connection for all commands: faster, and a server that drops new connections matters less.
  ssh_to=(ssh -o BatchMode=yes -o ConnectTimeout=10 -o ConnectionAttempts=3 -o ServerAliveInterval=15
    -o ControlMaster=auto -o ControlPersist=60 -o "ControlPath=$mux/s" "$host")
fi
on_host() { if [ -n "$host" ]; then "${ssh_to[@]}" "$(printf '%q ' "$@")"; else "$@"; fi; }
hang_up() { if [ -n "$host" ]; then "${ssh_to[@]}" -O exit 2>/dev/null || true; rm -rf "$mux"; fi; }

# shellcheck disable=SC2016 # expanded over there
runtime=$(on_host sh -c 'PATH=$PATH:/snap/bin; for x in $1; do command -v "$x" && exit; done; exit 1' - \
  "${FLEET_RUNTIME:-incus lxc}" </dev/null) || { echo "Neither incus nor lxc found${host:+ on $host}." >&2; exit 1; }
# It reads its standard input when there is one, hence </dev/null at most calls.
ct() { on_host "$runtime" "$@"; }
# shellcheck disable=SC2034 # used by the scripts that source this file
case "$runtime" in
  */lxc) default_image=ubuntu:24.04 ;;
  *) default_image=images:ubuntu/24.04/cloud ;;
esac

# Storage and network for a new container, where the default profile does not bring them, one word
# per line. Not with echo: it swallows "-n".
placement() {
  local devices pool net
  devices=$(ct profile device list default </dev/null)
  if ! grep -qx root <<<"$devices"; then
    pool=${FLEET_POOL:-$(ct storage list -f csv </dev/null | head -1 | cut -d, -f1)}
    printf '%s\n' -s "${pool:?no storage pool found}"
  fi
  if ! grep -qx eth0 <<<"$devices"; then
    net=${FLEET_NETWORK:-$(ct network list -f csv </dev/null | awk -F, '$2 == "bridge" && $3 == "YES" { print $1; exit }')}
    printf '%s\n' -n "${net:?no managed bridge found}"
  fi
}
# shellcheck disable=SC2016 # expanded in the container
online() { ct exec "$1" -- sh -c 'for i in $(seq 60); do getent hosts pypi.org >/dev/null && exit; sleep 1; done; exit 1' </dev/null ||
  { echo "$1 has no working network or DNS." >&2; exit 1; }; }
