#!/bin/bash
# fleetctl restore <file> --check          restore into a scratch database, count, throw it away
# fleetctl restore <file>                  replace the live database (the old one is kept aside)
# fleetctl restore <file> --recovery-key   the same on a new server: asks for your recovery key
set -euo pipefail
umask 077
file=${1:-} mode=${2:-}
case "$mode" in '' | --check | --recovery-key) ;; *) file='' ;; esac
[ -f "$file" ] || { sed -n '2,4s/^# //p' "$0" >&2; exit 2; }
file=$(readlink -f "$file")
here=$(dirname "$(readlink -f "$0")")
sql() { (cd / && runuser -u postgres -- env PGOPTIONS='-c client_min_messages=warning' psql -qXAt -v ON_ERROR_STOP=1 "$@"); }

key=
if [ "$mode" = --recovery-key ]; then
  if [ -t 0 ]; then read -rsp "Recovery key: " key; echo; else read -r key; fi
fi
work=$(mktemp -d)
new=kesiv_fleet_restore
trap 'rm -rf "$work"; [ -z "$new" ] || sql -c "DROP DATABASE IF EXISTS $new"' EXIT

# Everything that can fail happens on a scratch database first.
if [ -n "$key" ]; then
  age -d -i <(printf '%s\n' "$key") -o "$work/dump" "$file"
else
  age -d -i /etc/kesiv-fleet/vault_identity -o "$work/dump" "$file"
fi
sql -c "DROP DATABASE IF EXISTS $new" \
    -c "CREATE DATABASE $new OWNER fleet_owner TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C.UTF-8'" \
    -c "REVOKE CONNECT ON DATABASE $new FROM PUBLIC" -c "GRANT CONNECT ON DATABASE $new TO fleet_app, fleet_agent"
(cd / && runuser -u postgres -- pg_restore --exit-on-error -d "$new") < "$work/dump"
"$here/migrate.sh" "$new" # the backup may be older than the program
sql -d "$new" -c "SELECT 'servers: ' || (SELECT count(*) FROM servers) || ', credentials: ' ||
  (SELECT count(*) FROM secrets) || ', audit entries: ' || (SELECT count(*) FROM audit_log)"
if [ "$mode" = --check ]; then
  echo "This backup can be restored. Nothing was changed."
  exit 0
fi
if [ -n "$key" ]; then
  printf '%s\n' "$key" | FLEET_DATABASE=$new fleetctl adopt
fi

units=(kesiv-fleet-jobs.timer kesiv-fleet-backup.timer kesiv-fleet.service)
listener=$(systemctl is-active kesiv-fleet-agents.service || true)
systemctl stop "${units[@]}" kesiv-fleet-jobs.service kesiv-fleet-backup.service kesiv-fleet-agents.service
aside=kesiv_fleet_before_$(date -u +%Y%m%d_%H%M%S)
sql -c "ALTER DATABASE kesiv_fleet RENAME TO $aside" -c "ALTER DATABASE $new RENAME TO kesiv_fleet" && new=
systemctl start "${units[@]}"
[ "$listener" != active ] || systemctl start kesiv-fleet-agents.service
"$here/healthy.sh"
echo "Restored. The previous database is kept as $aside. Remove it when you no longer need it:"
echo "  runuser -u postgres -- dropdb $aside"
