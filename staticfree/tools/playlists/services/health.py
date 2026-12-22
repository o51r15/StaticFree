"""Playlist health: put back items Plex dropped because their file was replaced.

When Sonarr/Radarr/Lidarr (or a person) swaps a file, Plex may delete the old library item and
create a new one. The old item silently falls out of every playlist. We keep a light record
(baseline) of each playlist; when an item vanishes and its key no longer exists on the server, we
look for the new item with the same GUID and put it back where it was. Items a person removed on
purpose still exist in the library, so they are never put back.
"""
from __future__ import annotations

import json
import logging
import time

from .... import db
from ....core import plex
from . import edit
from .plexdata import PlaylistError, get_json, get_playlist, list_playlists, playlist_items, server

log = logging.getLogger("staticfree.playlists.health")
LIBTYPE = {"track": 10, "movie": 1, "episode": 4}


def plan_repair(baseline: list[str], current: list[str], replacements: dict[str, str]) -> list[str]:
    """Pure step. Insert each replacement where its lost item used to be (after the nearest earlier
    baseline item still present), keeping everything else exactly as it is now."""
    target = list(current)
    for i, old in enumerate(baseline):
        new = replacements.get(old)
        if not new or new in target:
            continue
        pos = 0
        for j in range(i - 1, -1, -1):
            prev = replacements.get(baseline[j], baseline[j])
            if prev in target:
                pos = target.index(prev) + 1
                break
        target.insert(pos, new)
    return target


def _sig(pl: dict) -> str:
    return f"{pl['updated']}:{pl['count']}"


def _slim(items: list[dict]) -> list[dict]:
    return [{"key": it["key"], "guid": it.get("guid"), "type": it.get("type"), "section": it.get("section"),
             "title": it.get("title")} for it in items]


def _existing(user_id: str, keys: list[str]) -> set[str]:
    """Which of these rating keys still exist on the server."""
    srv, found = server(user_id), set()
    for i in range(0, len(keys), 100):
        batch = keys[i:i + 100]
        try:
            mc = get_json(srv, "/library/metadata/" + ",".join(str(int(k)) for k in batch))
        except PlaylistError:
            continue   # 404 when none of them exist
        found |= {str(m.get("ratingKey")) for m in mc.get("Metadata", [])}
    return found


def find_by_guid(user_id: str, item: dict) -> str | None:
    guid, sec, libtype = item.get("guid"), item.get("section"), LIBTYPE.get(item.get("type") or "")
    if not guid or not sec or not libtype or guid.startswith(("local://", "com.plexapp.agents.none")):
        return None
    try:
        mc = get_json(server(user_id), f"/library/sections/{int(sec)}/all", {"guid": guid, "type": libtype})
    except (PlaylistError, ValueError):
        return None
    hits = [m for m in mc.get("Metadata", []) if m.get("guid") == guid]
    return str(hits[0]["ratingKey"]) if hits else None


def check_playlist(user_id: str, pl: dict, force: bool = False) -> dict:
    """Compare with the baseline; repair if needed; record a new baseline. Returns what happened."""
    row = db.query_one("SELECT * FROM baselines WHERE user=? AND pl_key=?", (user_id, pl["key"]))
    if row and row["sig"] == _sig(pl) and not force:
        return {"result": "unchanged"}
    items = playlist_items(user_id, pl["key"])
    cur = [it["key"] for it in items]
    repaired: list[dict] = []
    if row:
        base = json.loads(row["items"])
        cur_set = set(cur)
        lost = [b for b in base if b["key"] not in cur_set]
        if lost:
            still_there = _existing(user_id, [b["key"] for b in lost])
            replacements = {}
            for b in lost:
                if b["key"] in still_there:
                    continue       # removed on purpose: leave it out
                new = find_by_guid(user_id, b)
                if new and new not in cur_set:
                    replacements[b["key"]] = new
                    repaired.append({"title": b.get("title"), "old": b["key"], "new": new})
            if replacements:
                target = plan_repair([b["key"] for b in base], cur, replacements)
                edit.sync_to(user_id, pl["key"], target, "Before putting back replaced items")
                items = playlist_items(user_id, pl["key"])
                names = ", ".join(r["title"] or r["new"] for r in repaired[:3]) + ("…" if len(repaired) > 3 else "")
                db.log_activity(f"Put back {len(repaired)} replaced item(s) in \"{pl['title']}\" "
                                f"for {plex.user_title(user_id)}: {names}")
    fresh = get_playlist(user_id, pl["key"]) if repaired else pl
    db.execute("INSERT INTO baselines(user, pl_key, sig, items, updated) VALUES(?,?,?,?,?) "
               "ON CONFLICT(user, pl_key) DO UPDATE SET sig=excluded.sig, items=excluded.items, updated=excluded.updated",
               (user_id, pl["key"], _sig(fresh), json.dumps(_slim(items)), time.time()))
    return {"result": "repaired" if repaired else "recorded", "repaired": repaired}


def users_to_check() -> list[str]:
    if (db.get_setting("playlists.health_users", "all") or "all") == "owner":
        return [plex.OWNER]
    try:
        return [u["id"] for u in plex.list_users()]
    except Exception:  # noqa: BLE001 - plex.tv down: still check the owner
        return [plex.OWNER]


def run_all(progress=None) -> dict:
    counts: dict[str, int] = {"repaired_items": 0}
    if not plex.is_configured():
        return counts
    for uid in users_to_check():
        try:
            pls = [p for p in list_playlists(uid) if not p["smart"]]
        except Exception as e:  # noqa: BLE001
            log.warning("health: can't list playlists for %s: %s", uid, e)
            continue
        seen = {p["key"] for p in pls}
        for r in db.query("SELECT pl_key FROM baselines WHERE user=?", (uid,)):
            if r["pl_key"] not in seen:     # playlist deleted: forget it
                db.execute("DELETE FROM baselines WHERE user=? AND pl_key=?", (uid, r["pl_key"]))
        for p in pls:
            if progress:
                progress(sum(v for k, v in counts.items() if k != "repaired_items"), None,
                         f"Checking {plex.user_title(uid)}: {p['title']}")
            try:
                r = check_playlist(uid, p)
            except Exception as e:  # noqa: BLE001
                log.warning("health: %s/%s failed: %s", uid, p["key"], e)
                r = {"result": "error"}
            counts[r["result"]] = counts.get(r["result"], 0) + 1
            counts["repaired_items"] += len(r.get("repaired", []))
    db.set_setting("playlists.health_last", json.dumps({"at": time.time(), **counts}))
    return counts


def last_run() -> dict | None:
    v = db.get_setting("playlists.health_last")
    return json.loads(v) if v else None
