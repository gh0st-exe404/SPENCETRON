"""SQLite access layer (SPEC 4.5).

One connection in WAL mode shared by the whole process. Calls are short and synchronous, so the
asyncio code calls them directly; a re-entrant lock keeps the connection safe if something does
use it from a worker thread.

    db.q(sql, params)   -> list[dict]
    db.one(sql, params) -> dict | None
    db.x(sql, params)   -> lastrowid for INSERT/REPLACE, otherwise rowcount
    with db.tx(): ...   -> atomic block (nestable; rolls back on exception)

Never ``await`` inside a ``tx()`` block.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, created_at TEXT, expires_at TEXT, key_hash TEXT);
CREATE TABLE IF NOT EXISTS providers(id INTEGER PRIMARY KEY, name TEXT, base_url TEXT, api_key TEXT, model TEXT,
          headers TEXT, verify_tls INTEGER, vision INTEGER, context_tokens INTEGER, max_output_tokens INTEGER,
          temperature REAL, extra_body TEXT, is_default INTEGER, protocol TEXT DEFAULT 'openai');
CREATE TABLE IF NOT EXISTS bots(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, name TEXT, role TEXT, color TEXT,
     provider_id INTEGER, model TEXT, approval_mode TEXT, allowed_tools TEXT, allow_sudo INTEGER,
     allow_internet INTEGER, max_steps INTEGER, display INTEGER UNIQUE, paused INTEGER, created_at TEXT,
     last_activity_at TEXT, brain_review TEXT DEFAULT 'off');
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, bot_id INTEGER, run_id INTEGER, role TEXT, kind TEXT,
         content TEXT, reasoning TEXT, tool TEXT, source TEXT, image BLOB, created_at TEXT);
CREATE TABLE IF NOT EXISTS message_images(id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER, bot_id INTEGER,
         position INTEGER, mime TEXT, name TEXT, path TEXT, size INTEGER, width INTEGER, height INTEGER,
         data BLOB, created_at TEXT);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, bot_id INTEGER, run_id INTEGER, msg TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, bot_id INTEGER, source TEXT, status TEXT, steps INTEGER,
     started_at TEXT, ended_at TEXT, error TEXT, prompt_tokens INTEGER, completion_tokens INTEGER);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, bot_id INTEGER, message_id INTEGER, tool TEXT,
     args TEXT, status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS brain_meta(bot_id INTEGER, name TEXT, mode TEXT, enabled INTEGER,
     PRIMARY KEY(bot_id, name));
CREATE TABLE IF NOT EXISTS resources(id INTEGER PRIMARY KEY, bot_id INTEGER, name TEXT, kind TEXT, location TEXT,
     notes TEXT, env TEXT, mcp TEXT, mcp_state TEXT);
CREATE TABLE IF NOT EXISTS routines(id INTEGER PRIMARY KEY, bot_id INTEGER, name TEXT, schedule TEXT, prompt TEXT,
     enabled INTEGER, last_run_at TEXT, next_run_at TEXT, last_status TEXT);
CREATE TABLE IF NOT EXISTS pending_inputs(message_id INTEGER PRIMARY KEY, bot_id INTEGER, source TEXT,
     routine_id INTEGER, text TEXT, llm_text TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT, detail TEXT);

CREATE INDEX IF NOT EXISTS idx_messages_bot ON messages(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_message_images_msg ON message_images(message_id, id);
CREATE INDEX IF NOT EXISTS idx_message_images_bot ON message_images(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_history_bot ON history(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_runs_bot ON runs(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, id);
CREATE INDEX IF NOT EXISTS idx_resources_bot ON resources(bot_id, id);
CREATE INDEX IF NOT EXISTS idx_routines_bot ON routines(bot_id, id);
"""


class Database:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        # isolation_level=None -> autocommit; transactions are explicit via tx().
        self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),)
        )
        if self.path != ":memory:":
            # The database holds provider API keys and session hashes.
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)

    def _migrate(self) -> None:
        """Add columns that databases created by earlier builds lack (CREATE TABLE IF NOT
        EXISTS leaves an existing table as it is). New tables need nothing here: SCHEMA runs
        on every start, so a database from before ``message_images`` (the pictures a user
        attached to a chat message; ``messages.image`` stays the one screenshot of a tool
        call) simply gains the empty table."""
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "key_hash" not in columns:
            # NULL = a cookie-only session issued before session keys existed (see auth.py).
            self._conn.execute("ALTER TABLE sessions ADD COLUMN key_hash TEXT")
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(providers)").fetchall()}
        if "protocol" not in columns:
            # Wire protocol of the endpoint: 'openai' (chat/completions) | 'anthropic' (Messages
            # API). Every provider that existed before the column spoke the OpenAI protocol.
            self._conn.execute("ALTER TABLE providers ADD COLUMN protocol TEXT DEFAULT 'openai'")
        self._conn.execute("UPDATE providers SET protocol='openai' WHERE protocol IS NULL OR protocol=''")
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(bots)").fetchall()}
        if "brain_review" not in columns:
            # First-start brain structure review: 'off' | 'pending' | 'done' (brain_review.py).
            # Bots that existed before the feature never get an automatic review.
            self._conn.execute("ALTER TABLE bots ADD COLUMN brain_review TEXT DEFAULT 'off'")
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(resources)").fetchall()}
        # MCP servers (kind 'mcp'): ``mcp`` = configuration incl. secret headers/env (JSON),
        # ``mcp_state`` = cached tool list, server info and last error (JSON). NULL for every
        # other kind. bot_id 0 = a shared resource (applies to every bot), like brain_meta.
        for name in ("mcp", "mcp_state"):
            if name not in columns:
                self._conn.execute(f"ALTER TABLE resources ADD COLUMN {name} TEXT")

    # -- queries ---------------------------------------------------------------------------
    def q(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def one(self, sql: str, params: Sequence[Any] = ()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
            return dict(row) if row is not None else None

    def x(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            verb = sql.lstrip()[:7].upper()
            if verb.startswith("INSERT") or verb.startswith("REPLACE"):
                return int(cur.lastrowid or 0)
            return int(cur.rowcount)

    @contextlib.contextmanager
    def tx(self) -> Iterator["Database"]:
        """Atomic block. Nested blocks join the outer transaction."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._conn.execute("COMMIT")

    # -- settings helpers --------------------------------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str | None) -> None:
        if value is None:
            self.x("DELETE FROM settings WHERE key=?", (key,))
        else:
            self.x(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def close(self) -> None:
        with self._lock:
            with contextlib.suppress(sqlite3.Error):
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.close()
