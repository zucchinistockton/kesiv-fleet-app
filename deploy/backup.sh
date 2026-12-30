#!/bin/bash
# Dump the database, encrypted to this server's key and to the owner's offline recovery key.
# Keeps 14 days and never fewer than the 7 newest files.
set -euo pipefail
umask 077
dir=/var/backups/kesiv-fleet
cd /
install -d -m 700 "$dir"
sql() { runuser -u postgres -- psql -qXAt -v ON_ERROR_STOP=1 -d kesiv_fleet -c "$1"; }

keys=(-r "$(cat /etc/kesiv-fleet/vault_recipient)")
recovery=$(sql "SELECT value->>'recipient' FROM settings WHERE key = 'recovery'")
[ -z "$recovery" ] || keys+=(-r "$recovery") # empty until the owner has finished setup

file=$dir/fleet-$(date -u +%Y%m%d-%H%M%S).dump.age
trap 'rm -f "$file.part"' EXIT
runuser -u postgres -- pg_dump -Fc -d kesiv_fleet | age "${keys[@]}" > "$file.part"
mv "$file.part" "$file" # only a complete dump gets its final name

find "$dir" -name 'fleet-*.dump.age' | sort | head -n -7 | while read -r old; do
  find "$old" -mtime +14 -delete
done
# The dashboard warns when this gets old.
sql "INSERT INTO settings (key, value) VALUES ('backup_ok', jsonb_build_object('at', now()))
     ON CONFLICT (key) DO UPDATE SET value = excluded.value"
echo "$file ($(stat -c %s "$file") bytes)"
