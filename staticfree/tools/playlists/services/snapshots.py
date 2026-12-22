"""Snapshots: a copy of a playlist's items taken before every change. They power Undo, the
version history, restoring deleted playlists, and (later) repairing items Plex lost.
"""
from __future__ import annotations

import json
import time

from .... import db

KEEP_PER_PLAYLIST = 50
ITEM_FIELDS = ("key", "type", "title", "artist", "album", "show", "season", "episode", "year",
               "duration", "guid", "guids", "file")


def slim(items: list[dict]) -> list[dict]:
    return [{f: it.get(f) for f in ITEM_FIELDS if it.get(f) not in (None, "", [])} for it in items]


def save(user_id: str, key: str, title: str, items: list[dict], reason: str, meta: dict | None = None) -> int:
    payload = {"items": slim(items), "meta": meta or {}}
    sid = db.execute("INSERT INTO snapshots(playlist_key, plex_user, title, reason, created_at, items) "
                     "VALUES(?,?,?,?,?,?)", (str(key), user_id, title, reason, time.time(), json.dumps(payload)))
    db.execute("DELETE FROM snapshots WHERE playlist_key=? AND plex_user=? AND id NOT IN "
               "(SELECT id FROM snapshots WHERE playlist_key=? AND plex_user=? ORDER BY id DESC LIMIT ?)",
               (str(key), user_id, str(key), user_id, KEEP_PER_PLAYLIST))
    return sid


def load(snap_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM snapshots WHERE id=?", (int(snap_id),))
    if not row:
        return None
    d = dict(row)
    payload = json.loads(d.pop("items"))
    d["items"] = payload["items"] if isinstance(payload, dict) else payload
    d["meta"] = payload.get("meta", {}) if isinstance(payload, dict) else {}
    return d


def history(user_id: str, key: str, limit: int = 50) -> list[dict]:
    rows = db.query("SELECT id, title, reason, created_at, json_array_length(json_extract(items, '$.items')) AS n "
                    "FROM snapshots WHERE playlist_key=? AND plex_user=? ORDER BY id DESC LIMIT ?",
                    (str(key), user_id, limit))
    return [dict(r) for r in rows]


def deleted(user_id: str) -> list[dict]:
    """Playlists deleted through StaticFree that can still be restored."""
    rows = db.query("SELECT id, playlist_key, title, created_at, "
                    "json_array_length(json_extract(items, '$.items')) AS n, json_extract(items, '$.meta') AS meta "
                    "FROM snapshots WHERE plex_user=? AND reason='Deleted' ORDER BY id DESC LIMIT 100", (user_id,))
    return [dict(r) for r in rows]
