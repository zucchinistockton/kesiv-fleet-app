#!/bin/bash
# Install or update Kesiv Fleet on this machine: Ubuntu 24.04, run as root from an unpacked release.
# Safe to repeat. Never replaces the vault identity, the settings or data; rolls back the program if
# the new version does not answer.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
src=$PWD
version=$(cat VERSION)
base=/opt/kesiv-fleet
etc=/etc/kesiv-fleet
release=$base/releases/$version
say() { echo "==> $*"; }
sql() { (cd / && runuser -u postgres -- psql -qXAt -v ON_ERROR_STOP=1 "$@"); }

[ "$(id -u)" = 0 ] || { echo "run this as root" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "needs Python 3.12 or newer" >&2; exit 1; }

say "packages"
missing=()
for p in postgresql python3-venv age curl openssh-client; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
if [ ${#missing[@]} -gt 0 ]; then
  apt-get -q update >/dev/null
  NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive apt-get -qy install --no-install-recommends "${missing[@]}" >/dev/null
fi

say "database"
# The app logs in over the local socket as the system user of the same name: no database password exists.
# fleet_app runs the console, fleet_agent the listener that nodes can reach.
for user in fleet_app fleet_agent; do
  id "$user" >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin "$user"
done
read -r pg_version pg_cluster < <(pg_lsclusters -h | awk '{print $1, $2; exit}')
conf=/etc/postgresql/$pg_version/$pg_cluster/conf.d/kesiv-fleet.conf
if [ ! -e "$conf" ]; then
  cat > "$conf" <<'CONF'
# Local socket only, sized for a small machine.
listen_addresses = ''
max_connections = 30
shared_buffers = 64MB
maintenance_work_mem = 32MB
max_wal_size = 256MB
jit = off
CONF
  systemctl restart "postgresql@$pg_version-$pg_cluster"
fi
systemctl start "postgresql@$pg_version-$pg_cluster"
have() { [ "$(sql -c "$1")" = 1 ]; }
have "SELECT 1 FROM pg_roles WHERE rolname = 'fleet_owner'" || sql -c "CREATE ROLE fleet_owner NOLOGIN"
have "SELECT 1 FROM pg_roles WHERE rolname = 'fleet_app'" || sql -c "CREATE ROLE fleet_app LOGIN"
have "SELECT 1 FROM pg_roles WHERE rolname = 'fleet_agent'" || sql -c "CREATE ROLE fleet_agent LOGIN"
if ! have "SELECT 1 FROM pg_database WHERE datname = 'kesiv_fleet'"; then
  sql -c "CREATE DATABASE kesiv_fleet OWNER fleet_owner TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C.UTF-8'"
  sql -c "REVOKE CONNECT ON DATABASE kesiv_fleet FROM PUBLIC" 
fi
sql -c "GRANT CONNECT ON DATABASE kesiv_fleet TO fleet_app, fleet_agent"

say "program $version"
if [ ! -e "$release/.complete" ]; then
  rm -rf "$release"
  mkdir -p "$release"
  cp -r "$src"/{app,migrations,alembic.ini,requirements.lock,console,deploy,VERSION,kesiv-agent} "$release/"
  python3 -m venv "$release/venv"
  "$release/venv/bin/pip" install -q --no-cache-dir --disable-pip-version-check \
    --require-hashes --only-binary :all: -r "$release/requirements.lock"
  "$release/venv/bin/python" -m compileall -q "$release/app"
  touch "$release/.complete"
fi

say "vault identity"
install -d -m 755 "$etc"
if [ ! -e "$etc/vault_identity" ]; then
  # A new key cannot open credentials that an old key sealed, so never make one by accident.
  if [ "$(sql -d kesiv_fleet -c "SELECT to_regclass('secret_versions') IS NOT NULL")" = t ] &&
     [ "$(sql -d kesiv_fleet -c "SELECT count(*) FROM secret_versions")" != 0 ]; then
    echo "The database holds credentials but $etc/vault_identity is missing." >&2
    echo "Put the file back, or restore a backup with your recovery key: fleetctl restore <file> --recovery-key" >&2
    exit 1
  fi
  "$release/venv/bin/python" - "$etc" <<'PY'
import os, sys
from pyrage import x25519
key = x25519.Identity.generate()
fd = os.open(f"{sys.argv[1]}/vault_identity", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, f"{key}\n".encode())
os.close(fd)
with open(f"{sys.argv[1]}/vault_recipient", "w") as f:  # the public half, for backups
    f.write(f"{key.to_public()}\n")
PY
fi
[ -e "$etc/env" ] || install -m 644 "$src/deploy/env.example" "$etc/env"
install -d -m 700 /var/backups/kesiv-fleet

# The release that runs now, if there is a complete one.
previous=$(readlink -e "$base/current" || true)
[ -e "$previous/.complete" ] || previous=
if [ -n "$previous" ] && [ "$previous" != "$release" ]; then
  say "backup before the update"
  "$previous/deploy/backup.sh"
fi

say "migrations"
"$release/deploy/migrate.sh" kesiv_fleet

say "services"
switch() { ln -sfn "$1" "$base/current.new" && mv -T "$base/current.new" "$base/current"; }
# Container images of Incus and LXD switch LoadCredential and part of the sandbox off for every
# service (service.d/zzz-lxc-service.conf). Both work there, so say it again in a file that sorts later.
again() {
  install -d "/etc/systemd/system/$1.d"
  { echo "[Service]"; grep -E '^(LoadCredential|NoNewPrivileges|Protect[A-Za-z]+)=' "$2"; } > "/etc/systemd/system/$1.d/zzzz-kesiv-fleet.conf"
}
units() {
  install -m 644 "$1"/deploy/systemd/* /etc/systemd/system/
  local file
  for file in "$1"/deploy/systemd/*.service; do again "$(basename "$file")" "$file"; done
  again kesiv-fleet-cli-.service /dev/stdin <<'CLI' # the units that fleetctl starts
LoadCredential=vault_identity:/etc/kesiv-fleet/vault_identity
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
CLI
  install -m 755 "$1/deploy/fleetctl" /usr/local/bin/fleetctl
  systemctl daemon-reload
}
switch "$release"
units "$release"
systemctl enable -q kesiv-fleet.service kesiv-fleet-jobs.timer kesiv-fleet-backup.timer
systemctl restart kesiv-fleet.service
if ! "$release/deploy/healthy.sh"; then
  if [ -n "$previous" ] && [ "$previous" != "$release" ]; then
    say "version $version does not answer; going back to $(basename "$previous")"
    switch "$previous"
    units "$previous"
    systemctl restart kesiv-fleet.service
  fi
  exit 1
fi
systemctl try-restart kesiv-fleet-agents.service
systemctl start kesiv-fleet-jobs.timer kesiv-fleet-backup.timer
systemctl start kesiv-fleet-jobs.service || echo "warning: the first run of the hourly jobs failed: fleetctl logs" >&2
systemctl start kesiv-fleet-backup.service

# Keep this release and the two before it.
find "$base/releases" -mindepth 1 -maxdepth 1 ! -path "$release" -printf '%T@ %p\n' |
  sort -rn | tail -n +3 | cut -d' ' -f2- | xargs -r rm -rf --
say "version $version is running"
if [ "$(sql -d kesiv_fleet -c 'SELECT count(*) FROM users')" = 0 ]; then
  echo; echo "Next, create your sign-in:  fleetctl setup-link"
fi
