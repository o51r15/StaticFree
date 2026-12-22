"""Progress mode: Plex shows only what's left, StaticFree remembers the full order.

Turn it on for a playlist and every few minutes watched items are taken out of the Plex playlist
(for that user), so "play" always starts at the next unwatched item. The full order lives in our
database; Reset puts everything back. Items the user adds or removes in Plex are respected.
"""
from __future__ import annotations

import json
import time

from .... import db
from ....core import plex
from . import edit
from .plexdata import PlaylistError, get_playlist, playlist_items


def plan(master: list[str], hidden: list[str], current: list[tuple[str, bool]]) -> tuple[list[str], list[str], list[str]]:
    """Pure step. current = [(key, watched)] as Plex has it now.
    Returns (new master, new hidden, target list for Plex)."""
    cur_keys = [k for k, _ in current]
    cur_set = set(cur_keys)
    hidden_set = set(hidden)
    master = list(master)
    # Items the user added in Plex: place them after the item they follow in Plex.
    in_master = set(master)
    for i, k in enumerate(cur_keys):
        if k in in_master:
            continue
        prev = next((cur_keys[j] for j in range(i - 1, -1, -1) if cur_keys[j] in in_master), None)
        pos = master.index(prev) + 1 if prev is not None else 0
        master.insert(pos, k)
        in_master.add(k)
    # Items the user removed in Plex (and we didn't hide) are dropped from the order.
    master = [k for k in master if k in cur_set or k in hidden_set]
    hidden_set |= {k for k, watched in current if watched}
    hidden = [k for k in master if k in hidden_set]
    target = [k for k in master if k not in hidden_set]
    if not target and master:
        target = [master[-1]]      # Plex can't hold an empty playlist: keep the last one
    return master, hidden, target


def _plays(items: list[dict]) -> dict[str, int]:
    return {it["key"]: int(it.get("plays") or 0) for it in items}


def _row(user_id: str, key: str):
    return db.query_one("SELECT * FROM progress WHERE user=? AND pl_key=?", (user_id, str(key)))


def status(user_id: str, key: str) -> dict | None:
    row = _row(user_id, key)
    if not row:
        return None
    master, hidden = json.loads(row["master"]), json.loads(row["hidden"])
    left = len(master) - len(hidden)
    return {"total": len(master), "left": left, "finished": left <= 0, "message": row["message"],
            "last_run": row["last_run"]}


def enable(user_id: str, key: str, actor: str | None = None) -> dict:
    pl = get_playlist(user_id, key)
    if pl["smart"]:
        raise PlaylistError("Progress mode needs a regular playlist. Smart playlists are rebuilt by Plex.")
    items = playlist_items(user_id, key)
    if not items:
        raise PlaylistError("The playlist is empty.")
    db.execute("INSERT INTO progress(user, pl_key, title, master, hidden, plays, created_at) VALUES(?,?,?,?,?,?,?) "
               "ON CONFLICT(user, pl_key) DO NOTHING",
               (user_id, str(key), pl["title"], json.dumps([it["key"] for it in items]), "[]",
                json.dumps(_plays(items)), time.time()))
    db.log_activity(f"Turned on progress mode for \"{pl['title']}\"", actor=actor)
    return run_one(dict(_row(user_id, key)))


def reset(user_id: str, key: str, actor: str | None = None) -> dict:
    """Put every item back (in the remembered order) and start over."""
    row = _row(user_id, key)
    if not row:
        raise PlaylistError("Progress mode isn't on for this playlist.")
    master = json.loads(row["master"])
    current = [it["key"] for it in playlist_items(user_id, key)]
    extra = [k for k in current if k not in set(master)]
    res = edit.sync_to(user_id, str(key), master + extra, "Before resetting progress", actor=actor)
    plays = _plays(playlist_items(user_id, key))   # count plays from now on
    db.execute("UPDATE progress SET master=?, hidden='[]', plays=?, message=NULL, last_run=? WHERE id=?",
               (json.dumps(master + extra), json.dumps(plays), time.time(), row["id"]))
    db.log_activity(f"Reset progress for \"{row['title']}\"", actor=actor)
    return res


def disable(user_id: str, key: str, actor: str | None = None) -> None:
    row = _row(user_id, key)
    if not row:
        return
    try:
        reset(user_id, key, actor)
    except PlaylistError as e:
        if "no longer exists" not in e.user_message:
            raise          # keep the remembered order if putting it back failed

    db.execute("DELETE FROM progress WHERE id=?", (row["id"],))
    db.log_activity(f"Turned off progress mode for \"{row['title']}\"", actor=actor)


def run_one(row: dict) -> dict:
    try:
        get_playlist(row["user"], row["pl_key"])
    except PlaylistError as e:
        if "no longer exists" not in e.user_message:
            raise              # a hiccup, not a deleted playlist: try again next time
        db.execute("DELETE FROM progress WHERE id=?", (row["id"],))
        return {"result": "gone"}
    items = playlist_items(row["user"], row["pl_key"])
    # "Watched" means played since progress mode started, so a rewatch (or music you've played
    # before) doesn't vanish at once. Items added later start counting when first seen.
    base = json.loads(row.get("plays") or "{}")
    for it in items:
        base.setdefault(it["key"], it.get("plays", 0))
    current = [(it["key"], it.get("plays", 0) > base[it["key"]]) for it in items]
    master, hidden, target = plan(json.loads(row["master"]), json.loads(row["hidden"]), current)
    result = "unchanged"
    if target != [k for k, _ in current]:
        edit.sync_to(row["user"], row["pl_key"], target, "Progress mode")
        result = "updated"
    base = {k: v for k, v in base.items() if k in set(master)}
    left = len(master) - len(hidden)
    msg = "All watched. Reset to start again." if left <= 0 else None
    db.execute("UPDATE progress SET master=?, hidden=?, plays=?, message=?, last_run=? WHERE id=?",
               (json.dumps(master), json.dumps(hidden), json.dumps(base), msg, time.time(), row["id"]))
    return {"result": result, "left": left, "total": len(master)}


def run_all() -> dict:
    counts: dict[str, int] = {}
    if not plex.is_configured():
        return counts
    for row in db.query("SELECT * FROM progress"):
        try:
            what = run_one(dict(row))["result"]
        except Exception as e:  # noqa: BLE001
            db.execute("UPDATE progress SET message=? WHERE id=?", (getattr(e, "user_message", None) or str(e), row["id"]))
            what = "error"
        counts[what] = counts.get(what, 0) + 1
    return counts


def all_rows() -> list[dict]:
    out = []
    for r in db.query("SELECT * FROM progress ORDER BY title"):
        master, hidden = json.loads(r["master"]), json.loads(r["hidden"])
        out.append({"id": r["id"], "user": r["user"], "user_title": plex.user_title(r["user"]), "key": r["pl_key"],
                    "title": r["title"], "total": len(master), "left": len(master) - len(hidden),
                    "message": r["message"], "last_run": r["last_run"]})
    return out
