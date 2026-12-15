#!/usr/bin/env bash
# Back up or restore the backend's database (settings, calendar links, tokens,
# messages). Run on the server, in the folder with docker-compose.yml.
#
#   scripts/backup.sh [backup-folder]          # default backups/, keeps 30 copies
#   scripts/backup.sh restore <file.db.gz>     # checks the file, then replaces frame.db
#
# The database only: art pictures (data/art/) are not included; copy that folder
# separately if you want to keep them.
# A backup is a consistent copy taken while the app runs. Copies hold the
# tokens and calendar links: keep the folder private, and include it in an
# offsite backup. Nightly from cron, for example:
#   15 3 * * *  cd /srv/frameup && scripts/backup.sh >/dev/null
set -euo pipefail
cd "$(dirname "$0")/.."
DATA=data/frame.db

check() {   # a readable SQLite file with the app's tables, or stop
  python3 - "$1" "${2:-$1}" <<'PY'
import sqlite3, sys
try:
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    ok = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
except sqlite3.DatabaseError:
    ok, tables = False, set()
if not ok or not {"kv", "docs"} <= tables:
    sys.exit(f"{sys.argv[2]} is not a FrameUp database backup; nothing was changed.")
PY
}

if [ "${1:-}" = "restore" ]; then
  [ -f "${2:-}" ] || { sed -n '6,7p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
  TMP=$(mktemp); trap 'rm -f "$TMP"' EXIT
  gunzip -c "$2" > "$TMP"
  check "$TMP" "$2"
  docker compose stop frame
  [ -f "$DATA" ] && cp -p "$DATA" "${DATA}.before-restore"
  cat "$TMP" > "$DATA"          # keeps the file's owner (user 10001)
  rm -f "${DATA}-wal" "${DATA}-shm"
  docker compose start frame
  echo "Restored ${2}. The previous database is in ${DATA}.before-restore."
  exit 0
fi

OUT=${1:-backups}
mkdir -p "$OUT"; chmod 700 "$OUT"
FILE="${OUT}/frame-$(date +%Y%m%d-%H%M%S).db"
docker compose exec -T frame python -c \
  "import sqlite3; sqlite3.connect('/data/frame.db').backup(sqlite3.connect('/data/.backup.db'))"
mv data/.backup.db "$FILE"
check "$FILE"
gzip "$FILE"
ls -1t "$OUT"/frame-*.db.gz | tail -n +31 | xargs rm -f
echo "${FILE}.gz"
