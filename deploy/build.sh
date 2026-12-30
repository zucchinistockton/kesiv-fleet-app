#!/bin/bash
# Build a release: out/kesiv-fleet-<version>.tar.gz with the API, the built console and these scripts.
# Needs Go (version in agent/go.mod), Node and pnpm (versions in frontend/admin/package.json); deploy/host/update.sh brings its own.
set -euo pipefail
cd "$(dirname "$0")/.."

version=${FLEET_VERSION:-$(git show -s --format=%cd-%h --date=format:%Y%m%d HEAD)}
epoch=${SOURCE_DATE_EPOCH:-$(git show -s --format=%ct HEAD)}
[[ $version =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad version: $version" >&2; exit 1; }

(cd frontend/admin && pnpm install --frozen-lockfile && pnpm build)

# Same input, same bytes: no paths and no build id of this machine.
(cd agent && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 GOTOOLCHAIN=local go build -trimpath -buildvcs=false \
  -ldflags="-s -w -buildid= -X main.version=$version" -o ../out/kesiv-agent .)

mkdir -p out
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
root=$stage/kesiv-fleet-$version
mkdir "$root"
cp -r backend/app backend/migrations backend/alembic.ini backend/requirements.lock "$root/"
cp -r frontend/admin/dist "$root/console"
cp -r deploy "$root/deploy"
mv out/kesiv-agent "$root/kesiv-agent"
find "$root" -name __pycache__ -prune -exec rm -rf {} +
echo "$version" > "$root/VERSION"
# Same input, same bytes: fixed order, owner and times.
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$epoch" \
  -C "$stage" -cf - "kesiv-fleet-$version" | gzip -9n > "out/kesiv-fleet-$version.tar.gz"
(cd out && sha256sum "kesiv-fleet-$version.tar.gz" | tee "kesiv-fleet-$version.tar.gz.sha256")
