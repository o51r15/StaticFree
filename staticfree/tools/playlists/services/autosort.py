"""Playlists that stay sorted (foobar2000's "force-sorted" / MusicBee's auto-sort).

Plex always puts new items at the end, which is the #1 complaint about Plex playlists ("to play the
movie I added yesterday I have to scroll the whole list"). A kept-sorted playlist is put back in
order every few minutes, so "newest added first" really stays newest first in every Plex app.
"""
from __future__ import annotations

import time

from .... import db
from ....core import plex
from . import edit
from .plexdata import PlaylistError, get_playlist, playlist_items

MODES = {
    "added_desc": "Newest added first",
    "released": "Release / air date (oldest first)",
    "released_desc": "Release / air date (newest first)",
    "artist": "Artist, album, track",
    "show": "Show, season, episode",
    "title": "Title (A–Z)",
}


def _released(it: dict) -> str:
    return str(it.get("aired") or (f"{it['year']:04d}" if it.get("year") else "9999"))


def order(items: list[dict], mode: str) -> list[str]:
    """Pure: the keys in the order a mode asks for. Stable for ties (keeps the current order)."""
    idx = {id(it): n for n, it in enumerate(items)}

    def low(v):
        return str(v or "").lower()
    keys = {
        "added_desc": lambda it: -(it.get("pid") or 10**12),        # unsaved/new items count as newest
        "released": lambda it: (_released(it), low(it.get("show")), it.get("season") or 0, it.get("episode") or 0),
        "released_desc": None,
        "artist": lambda it: (low(it.get("album_artist") or it.get("artist")), it.get("year") or 0,
                              low(it.get("album")), it.get("disc") or 0, it.get("track") or 0),
        "show": lambda it: (low(it.get("show") or it.get("title")), it.get("season") or 0, it.get("episode") or 0),
        "title": lambda it: low(it.get("title")),
    }
    if mode == "released_desc":
        # reverse=True keeps equal items in their current order (stable); adding the index here would flip them.
        ordered = sorted(items, key=_released, reverse=True)
        return [it["key"] for it in ordered]
    if mode not in keys:
        raise PlaylistError("Unknown sort.")
    return [it["key"] for it in sorted(items, key=lambda it: (keys[mode](it), idx[id(it)]))]


def status(user_id: str, key: str) -> dict | None:
    row = db.query_one("SELECT * FROM autosort WHERE user=? AND pl_key=?", (user_id, str(key)))
    return {"mode": row["mode"], "label": MODES.get(row["mode"], row["mode"]), "message": row["message"]} if row else None


def set_mode(user_id: str, key: str, mode: str | None, actor: str | None = None) -> dict | None:
    if not mode:
        db.execute("DELETE FROM autosort WHERE user=? AND pl_key=?", (user_id, str(key)))
        db.log_activity("Stopped keeping a playlist sorted", actor=actor)
        return None
    if mode not in MODES:
        raise PlaylistError("Unknown sort.")
    pl = get_playlist(user_id, key)
    if pl["smart"]:
        raise PlaylistError("Smart playlists are ordered by their rules. Change the order in the rules instead.")
    if db.query_one("SELECT 1 FROM progress WHERE user=? AND pl_key=?", (user_id, str(key))):
        raise PlaylistError("Progress mode is on for this playlist. Turn it off first; it keeps its own order.")
    if db.query_one("SELECT 1 FROM links WHERE dst_user=? AND dst_key=? AND status!='removed'", (user_id, str(key))):
        raise PlaylistError("This copy updates itself from another playlist. Keep that one sorted instead.")
    db.execute("INSERT INTO autosort(user, pl_key, mode) VALUES(?,?,?) "
               "ON CONFLICT(user, pl_key) DO UPDATE SET mode=excluded.mode, message=NULL", (user_id, str(key), mode))
    db.log_activity(f"Keeping \"{pl['title']}\" sorted: {MODES[mode]}", actor=actor)
    return run_one({"user": user_id, "pl_key": str(key), "mode": mode})


def run_one(row: dict) -> dict:
    try:
        items = playlist_items(row["user"], row["pl_key"])
    except PlaylistError as e:
        if "no longer exists" in e.user_message:
            db.execute("DELETE FROM autosort WHERE user=? AND pl_key=?", (row["user"], row["pl_key"]))
            return {"result": "gone"}
        raise
    target = order(items, row["mode"])
    result = "unchanged"
    if target != [it["key"] for it in items]:
        edit.sync_to(row["user"], row["pl_key"], target, "Before keeping it sorted")
        result = "sorted"
    db.execute("UPDATE autosort SET message=NULL, last_run=? WHERE user=? AND pl_key=?",
               (time.time(), row["user"], row["pl_key"]))
    return {"result": result}


def run_all() -> dict:
    counts: dict[str, int] = {}
    if not plex.is_configured():
        return counts
    for row in db.query("SELECT * FROM autosort"):
        try:
            what = run_one(dict(row))["result"]
        except Exception as e:  # noqa: BLE001
            db.execute("UPDATE autosort SET message=? WHERE user=? AND pl_key=?",
                       (getattr(e, "user_message", None) or str(e), row["user"], row["pl_key"]))
            what = "error"
        counts[what] = counts.get(what, 0) + 1
    return counts
