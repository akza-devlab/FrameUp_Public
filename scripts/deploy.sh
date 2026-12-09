#!/usr/bin/env bash
# Deploy a commit of this repository to the server, and roll back the same way.
#
#   FRAME_HOST=<ssh host> FRAME_DIR=<folder on the server> scripts/deploy.sh [commit]
#
# Default commit: HEAD. Takes a backup first, ships the committed files (never
# local edits), rebuilds, and waits for the health check. If it fails, it says
# how to go back: run this again with the commit it names. Both settings can
# live in a local, git-ignored .deploy file (FRAME_HOST=... and FRAME_DIR=...).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .deploy ] && . ./.deploy
: "${FRAME_HOST:?Set FRAME_HOST (an ssh host) and FRAME_DIR (the folder on the server)}"
: "${FRAME_DIR:?Set FRAME_DIR, the folder on the server}"
COMMIT=$(git rev-parse --short "${1:-HEAD}")

PREVIOUS=$(ssh "$FRAME_HOST" "cat ${FRAME_DIR}/DEPLOYED_COMMIT 2>/dev/null || true")
echo "Deploying ${COMMIT} (now running: ${PREVIOUS:-unknown})"
ssh "$FRAME_HOST" "cd ${FRAME_DIR} && if [ -f data/frame.db ]; then scripts/backup.sh >/dev/null 2>&1 || echo 'note: no backup taken (first deploy with backup.sh?)'; fi"
git archive "$COMMIT" | ssh "$FRAME_HOST" "tar -x -C ${FRAME_DIR}"
# The containers run as user 10001; a data folder owned by anyone else stops the backend.
ssh "$FRAME_HOST" "cd ${FRAME_DIR} && mkdir -p data && { [ \"\$(stat -c %u data)\" = 10001 ] || chown -R 10001 data; } \
  && docker compose up -d --build && echo ${COMMIT} > DEPLOYED_COMMIT"

for _ in $(seq 1 30); do
  STATE=$(ssh "$FRAME_HOST" "cd ${FRAME_DIR} && docker inspect -f '{{.State.Health.Status}}' \$(docker compose ps -q frame)" 2>/dev/null || true)
  [ "$STATE" = "healthy" ] && { echo "Deployed ${COMMIT}: healthy."; exit 0; }
  sleep 4
done
echo "Deployed ${COMMIT}, but the backend is not healthy (${STATE:-no answer})." >&2
echo "See: ssh ${FRAME_HOST} 'cd ${FRAME_DIR} && docker compose logs --tail 30 frame'" >&2
[ -n "$PREVIOUS" ] && echo "Roll back: scripts/deploy.sh ${PREVIOUS}" >&2
exit 1
