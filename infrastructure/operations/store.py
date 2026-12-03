"""Persistent operation history and expiring, server-side sessions."""

from contextlib import contextmanager
import hashlib
from pathlib import Path
import secrets
import sqlite3
from time import time
from uuid import uuid4


class Store:
    def __init__(self, root):
        self.path = Path(root) / "console.sqlite3"
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, user_id TEXT, login TEXT, csrf TEXT, expires INTEGER
                );
                CREATE TABLE IF NOT EXISTS auth_requests (
                    state TEXT PRIMARY KEY, verifier TEXT, expires INTEGER
                );
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, target TEXT NOT NULL, action TEXT NOT NULL,
                    user_id TEXT NOT NULL, login TEXT NOT NULL, reason TEXT NOT NULL,
                    created_at INTEGER NOT NULL, status TEXT NOT NULL,
                    run_id INTEGER, finished_at INTEGER, detail TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_target
                    ON operations (target) WHERE finished_at IS NULL;
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def oauth_begin(self):
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        with self.connection() as db:
            db.execute("DELETE FROM auth_requests WHERE expires <= ?", (int(time()),))
            db.execute("INSERT INTO auth_requests VALUES (?, ?, ?)", (state, verifier, int(time()) + 600))
        return state, verifier

    def oauth_consume(self, state):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT verifier FROM auth_requests WHERE state = ? AND expires > ?",
                             (state, int(time()))).fetchone()
            db.execute("DELETE FROM auth_requests WHERE state = ?", (state,))
        return row["verifier"] if row else None

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def open_session(self, user_id, login):
        token = secrets.token_urlsafe(32)
        with self.connection() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (int(time()),))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                       (self.digest(token), user_id, login, secrets.token_urlsafe(32), int(time()) + 8 * 3600))
        return token

    def session(self, token):
        with self.connection() as db:
            row = db.execute("SELECT user_id, login, csrf FROM sessions WHERE token = ? AND expires > ?",
                             (self.digest(token), int(time()))).fetchone()
            return dict(row) if row else None

    def sign_out(self, token):
        with self.connection() as db:
            db.execute("DELETE FROM sessions WHERE token = ?", (self.digest(token),))

    def request(self, user, target, action, reason):
        identifier = uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO operations VALUES (?, ?, ?, ?, ?, ?, ?, 'requested', NULL, NULL, NULL)",
                       (identifier, target, action, user["user_id"], user["login"], reason, int(time())))
        return identifier

    def update(self, identifier, status, run_id=None, detail=None, final=False):
        with self.connection() as db:
            db.execute("""
                UPDATE operations SET status = ?, run_id = COALESCE(?, run_id), detail = ?, finished_at = ?
                WHERE id = ? AND finished_at IS NULL
            """, (status, run_id, detail, int(time()) if final else None, identifier))

    def history(self, active=False, maximum=50):
        condition = " WHERE finished_at IS NULL" if active else ""
        with self.connection() as db:
            rows = db.execute(f"SELECT * FROM operations{condition} ORDER BY created_at DESC, rowid DESC LIMIT ?",
                              (maximum,)).fetchall()
            return [dict(row) for row in rows]

    def latest(self):
        with self.connection() as db:
            rows = db.execute("""
                SELECT * FROM operations WHERE rowid IN (SELECT max(rowid) FROM operations GROUP BY target)
            """).fetchall()
            return {row["target"]: dict(row) for row in rows}

    def pending_request(self, identifier):
        with self.connection() as db:
            row = db.execute("""
                SELECT target, action, user_id, status, run_id FROM operations
                WHERE id = ? AND finished_at IS NULL
            """, (identifier,)).fetchone()
            return dict(row) if row else None
