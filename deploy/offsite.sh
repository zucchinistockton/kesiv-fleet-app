#!/bin/bash
# offsite.sh setup <user@host> [port]   make a key for a second machine and say what to add there
# offsite.sh send                       copy the newest backup to it (runs after every backup)
#
# The key can do one thing over there: add a file. It cannot read, change or delete what is there,
# and it cannot log in. So whoever takes over this container still cannot reach the older copies.
set -euo pipefail
umask 077
etc=/etc/kesiv-fleet
key=$etc/offsite_key
folder=backups/kesiv-fleet
die() { echo "$*" >&2; exit 1; }

case "${1:-}" in
  setup)
    to=${2:-} port=${3:-22}
    [[ $to =~ ^[a-z_][a-z0-9_-]*@[A-Za-z0-9.:-]+$ && $port =~ ^[0-9]{1,5}$ ]] || { sed -n '2,3s/^# //p' "$0" >&2; exit 2; }
    [ -e "$key" ] || ssh-keygen -q -t ed25519 -N '' -C "kesiv-fleet backups" -f "$key"
    ssh-keyscan -T 10 -t ed25519 -p "$port" "${to#*@}" > "$etc/offsite_known_hosts" 2>/dev/null || true
    [ -s "$etc/offsite_known_hosts" ] || die "${to#*@} does not answer on port $port."
    printf '%s %s\n' "$to" "$port" > "$etc/offsite"
    echo "Its host key, compare it over there (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub):"
    ssh-keygen -lf "$etc/offsite_known_hosts" | cut -d' ' -f2
    echo; echo "Add this one line to ~/.ssh/authorized_keys of ${to%@*} there:"; echo
    # shellcheck disable=SC2016 # expanded on the other machine
    printf 'restrict,command="umask 077; d=~/%s; mkdir -p $d && [ $(ls $d | wc -l) -lt 3000 ] && f=$d/fleet-$(date -u +%%%%Y%%%%m%%%%d-%%%%H%%%%M%%%%S).dump.age && head -c 500000000 > $f.part && [ -s $f.part ] && mv -n $f.part $f && sha256sum < $f" %s\n' \
      "$folder" "$(cat "$key.pub")" | sed 's/%%/%/g'
    echo; echo "Then test it:  fleetctl backup" ;;
  send)
    read -r to port < "$etc/offsite"
    file=$(find /var/backups/kesiv-fleet -name 'fleet-*.dump.age' | sort | tail -1)
    [ -n "$file" ] || die "There is no backup yet."
    there=$(ssh -i "$key" -p "$port" -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=20 \
      -o ServerAliveInterval=15 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$etc/offsite_known_hosts" \
      -o GlobalKnownHostsFile=/dev/null "$to" < "$file" | cut -d' ' -f1)
    [ "$there" = "$(sha256sum < "$file" | cut -d' ' -f1)" ] || die "The copy on ${to#*@} differs or is missing."
    cd / && runuser -u postgres -- psql -qXAt -v ON_ERROR_STOP=1 -d kesiv_fleet -c \
      "INSERT INTO settings (key, value) VALUES ('offsite_ok', jsonb_build_object('at', now()))
       ON CONFLICT (key) DO UPDATE SET value = excluded.value"
    echo "$(basename "$file") is on ${to#*@}, checksum compared" ;;
  *) sed -n '2,3s/^# //p' "$0" >&2; exit 2 ;;
esac
