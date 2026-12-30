#!/bin/bash
# Build the checked-out commit in a throwaway container and install it. For the first install and
# for every update, from a checkout of this repo. On the server itself, as root:
#   git pull && deploy/host/update.sh
# or from another machine that can log in there; the server then needs neither git nor this repo:
#   git pull && FLEET_HOST=myhost deploy/host/update.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
# shellcheck source=deploy/host/lib.sh
. deploy/host/lib.sh
box=$name-build
# Official downloads, pinned by checksum. Keep in step with frontend/admin/package.json and CI.
node=26.15.1
node_sha=1866b4e5a0116e006cdffd40c32980429760613406df18fa5e8900efd0a662cd
pnpm=12.15.0
pnpm_sha=402f7045b1e0587acb1542f18d38afbccb6babf3c7451394e6fb3d9f0160c6ca
go=1.27.5
go_sha=174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91

[ -z "$(git status --porcelain)" ] || { echo "Uncommitted changes here. Only commits are deployed." >&2; exit 1; }
version=$(git show -s --format=%cd-%h --date=format:%Y%m%d HEAD)

image=${FLEET_IMAGE:-}
if [ -z "$image" ]; then
  # The controller's own image, if it is still cached: it is dropped after some days.
  image=$(ct config get "$name" volatile.base_image 2>/dev/null </dev/null || true)
  [ -n "$image" ] && ct image info "$image" >/dev/null 2>&1 </dev/null || image=$default_image
fi
cleanup() { ct delete -f "$box" >/dev/null 2>&1 </dev/null || true; }
trap 'cleanup; hang_up' EXIT
cleanup
echo "==> building $version${host:+ on $host}"
words=$(placement)
mapfile -t place <<<"$words"
[ -n "$words" ] || place=()
ct launch "$image" "$box" "${place[@]}" -c limits.memory=1GiB -c limits.cpu=2 -c limits.cpu.priority=1 \
  -c user.purpose="Kesiv Fleet build; deleted when done" </dev/null >/dev/null
ct exec "$box" -- cloud-init status --wait >/dev/null 2>&1 </dev/null || true
online "$box"
git archive HEAD | ct exec "$box" -- sh -c 'mkdir /src && tar x -C /src'
ct exec "$box" -- bash -s -- "$node" "$node_sha" "$pnpm" "$pnpm_sha" "$go" "$go_sha" <<'IN'
set -euo pipefail
cd /root
(apt-get -q update && NEEDRESTART_SUSPEND=1 apt-get -qy install --no-install-recommends curl ca-certificates libatomic1) >/dev/null 2>&1 </dev/null
curl -fsSo node.tgz "https://nodejs.org/dist/v$1/node-v$1-linux-x64.tar.gz" &
curl -fsSLo go.tgz "https://go.dev/dl/go$5.linux-amd64.tar.gz" &
# The program itself: the "pnpm" package is only a launcher that downloads this one.
curl -fsSo pnpm.tgz "https://registry.npmjs.org/@pnpm/exe.linux-x64/-/exe.linux-x64-$3.tgz" &
wait
printf '%s  node.tgz\n%s  pnpm.tgz\n%s  go.tgz\n' "$2" "$4" "$6" | sha256sum -c --quiet
tar xzf node.tgz -C /usr/local --strip-components=1 --no-same-owner
tar xzf pnpm.tgz -C /usr/local/bin --strip-components=1 --no-same-owner package/pnpm
tar xzf go.tgz -C /usr/local --no-same-owner
ln -s /usr/local/go/bin/go /usr/local/bin/go
IN
ct exec "$box" --env FLEET_VERSION="$version" --env SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)" \
  --env CI=true -- /src/deploy/build.sh </dev/null >/dev/null

mkdir -p out
rm -f out/kesiv-fleet-*.tar.gz out/kesiv-fleet-*.tar.gz.sha256
for file in "kesiv-fleet-$version.tar.gz" "kesiv-fleet-$version.tar.gz.sha256"; do
  ct exec "$box" -- cat "/src/out/$file" </dev/null > "out/$file"
done
cleanup
FLEET_IMAGE=$image deploy/host/deploy.sh "out/kesiv-fleet-$version.tar.gz"
