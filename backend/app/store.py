"""SQLite storage: a key/value table for settings and state, and a document
table for messages and reminders."""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone


class Store:
    def __init__(self, path: str):
        self.lock = threading.Lock()
        try:
            self.db = sqlite3.connect(path, check_same_thread=False)
            with self.lock, self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                self.db.execute(
                    "CREATE TABLE IF NOT EXISTS docs (kind TEXT NOT NULL, id TEXT NOT NULL, "
                    "created TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, id))"
                )
                self.db.execute("CREATE TABLE IF NOT EXISTS _write_check (a)")
                self.db.execute("DROP TABLE _write_check")
        except sqlite3.OperationalError as exc:
            folder = os.path.dirname(os.path.abspath(path))
            raise SystemExit(
                f"Cannot write the database {path} ({exc}). The data folder must belong to the user "
                f"the app runs as (uid {os.getuid()}). On the host, run: chown -R {os.getuid()} "
                f"<the folder mounted at {folder}>") from exc

    # --- key/value -------------------------------------------------------
    def get(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )

    # --- documents -------------------------------------------------------
    def add(self, kind: str, data: dict, prefix: str) -> dict:
        doc = dict(data)
        doc["id"] = f"{prefix}_{uuid.uuid4().hex[:10]}"
        doc["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO docs (kind, id, created, data) VALUES (?, ?, ?, ?)",
                (kind, doc["id"], doc["created_at"], json.dumps(doc)),
            )
        return doc

    def list(self, kind: str) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT data FROM docs WHERE kind=? ORDER BY created DESC, rowid DESC", (kind,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def find(self, kind: str, doc_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT data FROM docs WHERE kind=? AND id=?", (kind, doc_id)).fetchone()
        return json.loads(row[0]) if row else None

    def patch(self, kind: str, doc_id: str, changes: dict) -> dict | None:
        doc = self.find(kind, doc_id)
        if doc is None:
            return None
        doc.update(changes)
        with self.lock, self.db:
            self.db.execute("UPDATE docs SET data=? WHERE kind=? AND id=?", (json.dumps(doc), kind, doc_id))
        return doc

    def delete(self, kind: str, doc_id: str) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM docs WHERE kind=? AND id=?", (kind, doc_id))
        return cur.rowcount > 0

    def prune(self, kind: str, days: int) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.lock, self.db:
            self.db.execute("DELETE FROM docs WHERE kind=? AND created<?", (kind, cutoff))
