#!/usr/bin/env bash
# Package the dashboard and install it on the TV in one go.
# Run again after a firmware update removes the app.
#
#   scripts/install-tv.sh <tv-ip> <backend-url> <tv-token> [signing-profile]
#
# Needs Tizen Studio's command line tools (`tizen` and `sdb`) on PATH, a
# certificate profile created in Tizen Studio's Certificate Manager, and
# Developer Mode switched on at the TV with this computer's IP entered.
set -euo pipefail

if [ $# -lt 3 ]; then
  sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi
TV_IP=$1 BACKEND=${2%/} TOKEN=$3 PROFILE=${4:-}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT

for tool in tizen sdb; do
  command -v "$tool" >/dev/null || { echo "Missing '$tool'. Install Tizen Studio and add its tools to PATH." >&2; exit 1; }
done

cp "$ROOT"/dashboard/{index.html,style.css,app.js,icons.js,config.xml,icon.png} "$BUILD/"
printf 'window.FRAME_CONFIG = { backend: "%s", token: "%s" };\n' "$BACKEND" "$TOKEN" > "$BUILD/config.js"

echo "Packaging…"
if [ -n "$PROFILE" ]; then
  tizen package -t wgt -s "$PROFILE" -o "$BUILD/out" -- "$BUILD"
else
  tizen package -t wgt -o "$BUILD/out" -- "$BUILD"
fi
WGT=$(ls "$BUILD"/out/*.wgt | head -n 1)
# The package is named after the app ("Frame Ambient.wgt"); the TV's installer
# breaks on the space, so give it a plain name.
mv "$WGT" "$BUILD/out/FrameAmbient.wgt"
WGT="$BUILD/out/FrameAmbient.wgt"

echo "Connecting to ${TV_IP}…"
sdb connect "$TV_IP:26101"
TARGET=$(sdb devices | awk -v ip="$TV_IP" '$1 ~ ip {print $3}' | head -n 1)
[ -n "$TARGET" ] || { echo "The TV did not show up in 'sdb devices'. Is Developer Mode on, with this computer's IP?" >&2; exit 1; }

echo "Installing on ${TARGET}…"
tizen install -n "$(basename "$WGT")" -t "$TARGET" -- "$(dirname "$WGT")"
echo "Installed. App id: $(grep -o 'tizen:application id="[^"]*"' "$ROOT/dashboard/config.xml" | cut -d'"' -f2)"
