"""SQLite storage with numbered migrations.

Each caller gets its own connection (cheap with SQLite). WAL mode lets background jobs write
while web requests read.
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_db_path: Path | None = None
_write_lock = threading.RLock()

MIGRATIONS: list[str] = [
    # 1: core tables
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE accounts (
        id INTEGER PRIMARY KEY,           -- plex.tv account id
        username TEXT NOT NULL,
        title TEXT,
        thumb TEXT,
        token TEXT,                       -- plex.tv token, only kept for the admin
        is_admin INTEGER NOT NULL DEFAULT 0,
        allowed INTEGER NOT NULL DEFAULT 0,
        last_login REAL
    );
    CREATE TABLE snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        playlist_key TEXT NOT NULL,
        plex_user TEXT NOT NULL,          -- whose playlist ("owner" or plex user id)
        title TEXT NOT NULL,
        reason TEXT NOT NULL,
        created_at REAL NOT NULL,
        items TEXT NOT NULL               -- json list of item dicts
    );
    CREATE INDEX ix_snapshots_pl ON snapshots(playlist_key, plex_user, created_at);
    CREATE TABLE jobs (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL,             -- queued, running, done, failed
        progress INTEGER NOT NULL DEFAULT 0,
        total INTEGER NOT NULL DEFAULT 0,
        message TEXT,
        result TEXT,
        created_at REAL NOT NULL,
        finished_at REAL
    );
    CREATE TABLE activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        level TEXT NOT NULL,
        actor TEXT,
        message TEXT NOT NULL
    );
    """,
    # 2: linked (synced) playlist copies for other users
    """
    CREATE TABLE links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        src_user TEXT NOT NULL,
        src_key TEXT NOT NULL,
        dst_user TEXT NOT NULL,
        dst_key TEXT,
        title TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'ok',     -- ok, error, removed
        message TEXT,
        src_updated INTEGER NOT NULL DEFAULT 0,
        src_fp TEXT,                           -- fingerprint of the original's items at last sync
        last_synced REAL,
        created_at REAL NOT NULL,
        UNIQUE(src_user, src_key, dst_user)
    );
    """,
    # 3: automation - playlist files in a folder, progress mode, health baselines
    """
    CREATE TABLE folder_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        file TEXT NOT NULL,                    -- name relative to the sync folder
        direction TEXT NOT NULL,               -- in: file -> Plex, out: Plex -> file
        pl_key TEXT,
        status TEXT NOT NULL DEFAULT 'ok',     -- ok, error
        message TEXT,
        last_sig TEXT,                         -- what we last synced (file hash or item fingerprint)
        last_run REAL,
        created_at REAL NOT NULL,
        UNIQUE(user, file)
    );
    CREATE TABLE progress (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        pl_key TEXT NOT NULL,
        title TEXT NOT NULL,
        master TEXT NOT NULL,                  -- JSON list of keys: the full order
        hidden TEXT NOT NULL DEFAULT '[]',     -- JSON list of keys taken out because they were watched
        plays TEXT NOT NULL DEFAULT '{}',      -- JSON {key: play count when progress started}
        message TEXT,
        last_run REAL,
        created_at REAL NOT NULL,
        UNIQUE(user, pl_key)
    );
    CREATE TABLE baselines (
        user TEXT NOT NULL,
        pl_key TEXT NOT NULL,
        sig TEXT NOT NULL,                     -- updatedAt:leafCount when the items were recorded
        items TEXT NOT NULL,                   -- JSON [{key, guid, section, title}]
        updated REAL NOT NULL,
        PRIMARY KEY(user, pl_key)
    );
    """,
    # 4: rule-built playlists, kept-sorted playlists, folders (StaticFree only)
    """
    CREATE TABLE smart_rules (
        user TEXT NOT NULL,
        pl_key TEXT NOT NULL,
        spec TEXT NOT NULL,                    -- JSON {kind, section, match, rules[], order, limit}
        live INTEGER NOT NULL DEFAULT 1,       -- 1: Plex smart playlist, 0: one-time result
        updated REAL NOT NULL,
        PRIMARY KEY(user, pl_key)
    );
    CREATE TABLE autosort (
        user TEXT NOT NULL,
        pl_key TEXT NOT NULL,
        mode TEXT NOT NULL,                    -- see services/autosort.py MODES
        message TEXT,
        last_run REAL,
        PRIMARY KEY(user, pl_key)
    );
    CREATE TABLE folders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT NOT NULL,
        name TEXT NOT NULL,
        UNIQUE(user, name)
    );
    CREATE TABLE folder_items (
        user TEXT NOT NULL,
        pl_key TEXT NOT NULL,
        folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
        PRIMARY KEY(user, pl_key)
    );
    """,
]


def _owner_only(path: Path) -> None:
    """The database holds the owner's Plex token and the session key: readable by its owner only. SQLite gives
    its -wal and -shm files the same permissions as the database. The folder is left as it is: it may be one
    the person shares. No effect on Windows, where the folder's own permissions apply."""
    for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        with contextlib.suppress(OSError):
            if p.exists():
                os.chmod(p, 0o600)


def init_db(path: Path) -> None:
    global _db_path
    _db_path = path
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # made with owner-only permissions from the start, not world-readable for a moment first
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    _owner_only(path)
    with _write_lock, session() as con:
        con.execute("PRAGMA journal_mode=WAL")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            con.executescript(f"BEGIN; {sql} PRAGMA user_version={i}; COMMIT;")


def connect() -> sqlite3.Connection:
    if _db_path is None:
        raise RuntimeError("database not initialised")
    con = sqlite3.connect(_db_path, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


@contextmanager
def session():
    """A connection that is always closed. Use for multi-statement work; wrap writes in BEGIN/COMMIT."""
    con = connect()
    try:
        yield con
    finally:
        con.close()


def execute(sql: str, params: tuple | dict = ()) -> int:
    """Run one write statement. Returns lastrowid."""
    with _write_lock, session() as con:
        return con.execute(sql, params).lastrowid


def query(sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
    with session() as con:
        return con.execute(sql, params).fetchall()


def query_one(sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
    with session() as con:
        return con.execute(sql, params).fetchone()


# --- settings ---------------------------------------------------------------

def get_setting(key: str, default: Any = None) -> Any:
    row = query_one("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(row["value"]) if row else default


def set_setting(key: str, value: Any) -> None:
    execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )


def log_activity(message: str, level: str = "info", actor: str | None = None) -> None:
    execute(
        "INSERT INTO activity(ts, level, actor, message) VALUES(?,?,?,?)",
        (time.time(), level, actor, message),
    )
