"""Changing playlists in Plex. Every change goes through sync_to(), which snapshots first and then
moves the playlist to the wanted list with the fewest calls (see planner.py).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import quote

from plexapi.server import PlexServer

from .... import db
from . import planner, snapshots
from .plexdata import PlaylistError, get_json, get_playlist, normalize_item, playlist_items, server

log = logging.getLogger("staticfree.playlists.edit")
ADD_BATCH = 100
Progress = Callable[[int, int, str], None]


def _req(srv: PlexServer, method: str, path: str, params: dict | None = None, files=None, data=None):
    r = srv._session.request(method, srv.url(path), params=params or {}, data=data, files=files, timeout=120,
                             headers={"X-Plex-Token": srv._token, "Accept": "application/json"})
    if r.status_code >= 400:
        log.warning("%s %s -> %s %s", method, path, r.status_code, r.text[:200])
        raise PlaylistError(f"Plex refused the change (error {r.status_code}).")
    return r


def _item_uri(srv: PlexServer, keys: list[str]) -> str:
    joined = ",".join(str(int(k)) for k in keys)
    return f"server://{srv.machineIdentifier}/com.plexapp.plugins.library/library/metadata/{joined}"


def _current(srv_user: str, key: str) -> list[dict]:
    return playlist_items(srv_user, key)


def _ensure_editable(pl: dict) -> None:
    if pl["smart"]:
        raise PlaylistError("Smart playlists are built by Plex from rules, so their items can't be edited. "
                            "Use \"Convert to regular playlist\" first.")


def sync_to(user_id: str, key: str, target: list[str], reason: str, base: str | None = None,
            progress: Progress | None = None, actor: str | None = None) -> dict:
    """Make playlist `key` contain exactly `target` (rating keys, in order). Returns a summary.

    base: fingerprint of the list the user was editing; if Plex's playlist changed since, refuse
    rather than overwrite someone else's edit.
    """
    progress = progress or (lambda *a: None)
    srv = server(user_id)
    pl = get_playlist(user_id, key)
    _ensure_editable(pl)
    items = _current(user_id, key)
    cur_keys = [it["key"] for it in items]
    if base and planner.keys_fingerprint(cur_keys) != base:
        raise PlaylistError("This playlist was changed somewhere else since you opened it. "
                            "Reload to see the latest version, then make your change again.")
    if not target:
        raise PlaylistError("A playlist needs at least one item. Use Delete playlist if you want it gone.")
    if cur_keys == target:
        return {"changed": False, "snapshot": None, "removed": 0, "added": 0, "moved": 0}
    snap = snapshots.save(user_id, key, pl["title"], items, reason)

    current = [(it["pid"], it["key"]) for it in items]
    orig_pids = {p for p, _ in current}
    removes = planner.plan_removals(current, target)
    removed = set(removes)
    adds = planner.plan_additions([k for p, k in current if p not in removed], target)
    total = len(removes) + len(adds) + max(1, len(target) // 4)  # rough until moves are known
    done = 0
    # Add before removing: removing every item first would make Plex delete the playlist.
    for i in range(0, len(adds), ADD_BATCH):
        batch = adds[i:i + ADD_BATCH]
        _req(srv, "PUT", f"/playlists/{int(key)}/items", {"uri": _item_uri(srv, batch)})
        done += len(batch)
        progress(done, total, "Adding items")
    for pid in removes:
        _req(srv, "DELETE", f"/playlists/{int(key)}/items/{int(pid)}")
        done += 1
        progress(done, total, "Removing items")

    skipped = 0
    if adds:
        items = _current(user_id, key)
        current = [(it["pid"], it["key"]) for it in items]
        missing = planner.plan_additions([k for _, k in current], target)
        if missing:
            # Plex silently skips items this user can't access, or of the wrong type for the playlist.
            target = _drop_from_end(target, missing)
            skipped = len(missing)
            log.info("playlist %s: %d items were not accepted by Plex", key, skipped)
    else:
        current = [c for c in current if c[0] not in removed]
    new_pids = {p for p, _ in current} - orig_pids
    moves = planner.plan_moves(current, target, always_move=new_pids)
    total = done + len(moves)
    moved = 0
    for attempt in range(4):
        for pid, after in moves:
            params = {"after": int(after)} if after is not None else None
            _req(srv, "PUT", f"/playlists/{int(key)}/items/{int(pid)}/move", params)
            done += 1
            moved += 1
            progress(done, max(total, done), "Putting items in order")
        fresh = _current(user_id, key)
        final = [it["key"] for it in fresh]
        if final == target:
            break
        # Plex occasionally files an item in a slightly different spot; re-plan from what it has now.
        log.info("playlist %s: order differs after pass %d, correcting", key, attempt + 1)
        moves = planner.plan_moves([(it["pid"], it["key"]) for it in fresh], target)
        total = done + len(moves)
    else:
        log.error("playlist %s: order check failed after sync", key)
        raise PlaylistError("Plex didn't end up with the expected order. Your previous version is saved "
                            "in History if you want to go back.")
    db.log_activity(f"Saved \"{pl['title']}\" ({len(removes)} removed, {len(adds) - skipped} added, "
                    f"{moved} moved)", actor=actor)
    return {"changed": True, "snapshot": snap, "removed": len(removes), "added": len(adds) - skipped,
            "skipped": skipped, "moved": moved, "fingerprint": planner.keys_fingerprint(final),
            "count": len(final)}


def _drop_from_end(target: list[str], missing: list[str]) -> list[str]:
    """Remove one occurrence of each missing key, starting from the end of the list."""
    from collections import Counter
    left = Counter(missing)
    out: list[str] = []
    for k in reversed(target):
        if left[k] > 0:
            left[k] -= 1
            continue
        out.append(k)
    return out[::-1]


def create(user_id: str, title: str, keys: list[str], summary: str = "", actor: str | None = None) -> dict:
    """Create a regular playlist. Plex can't hold an empty playlist, so at least one item is needed."""
    if not keys:
        raise PlaylistError("Add at least one item before saving. Plex can't store an empty playlist.")
    title = title.strip() or "New playlist"
    srv = server(user_id)
    first = keys[:ADD_BATCH]
    r = _req(srv, "POST", "/playlists", {"type": _playlist_type(srv, first[0]), "title": title, "smart": 0,
                                         "uri": _item_uri(srv, first)})
    meta = (r.json().get("MediaContainer", {}).get("Metadata") or [{}])[0]
    new_key = str(meta.get("ratingKey"))
    if not new_key or new_key == "None":
        raise PlaylistError("Plex didn't create the playlist.")
    for i in range(ADD_BATCH, len(keys), ADD_BATCH):
        _req(srv, "PUT", f"/playlists/{new_key}/items", {"uri": _item_uri(srv, keys[i:i + ADD_BATCH])})
    if summary:
        edit_details(user_id, new_key, summary=summary)
    db.log_activity(f"Created playlist \"{title}\" with {len(keys)} items", actor=actor)
    return {"key": new_key}


def _playlist_type(srv: PlexServer, item_key: str) -> str:
    mc = get_json(srv, f"/library/metadata/{int(item_key)}")
    t = (mc.get("Metadata") or [{}])[0].get("type")
    return {"track": "audio", "photo": "photo"}.get(t, "video")


def edit_details(user_id: str, key: str, title: str | None = None, summary: str | None = None,
                 actor: str | None = None) -> None:
    srv = server(user_id)
    params = {}
    if title is not None:
        if not title.strip():
            raise PlaylistError("The name can't be empty.")
        params["title"] = title.strip()
    if summary is not None:
        params["summary"] = summary
    if params:
        _req(srv, "PUT", f"/playlists/{int(key)}", params)
        db.log_activity(f"Edited details of playlist {params.get('title', key)}", actor=actor)


def upload_poster(user_id: str, key: str, data: bytes) -> None:
    srv = server(user_id)
    _req(srv, "POST", f"/library/metadata/{int(key)}/posters", data=data)


def delete(user_id: str, key: str, actor: str | None = None) -> int:
    pl = get_playlist(user_id, key)
    try:
        items = playlist_items(user_id, key)
    except PlaylistError:
        items = []
    snap = snapshots.save(user_id, key, pl["title"], items, "Deleted",
                          meta={"summary": pl["summary"], "type": pl["type"], "smart": pl["smart"],
                                "content": pl.get("content")})
    _req(server(user_id), "DELETE", f"/playlists/{int(key)}")
    db.log_activity(f"Deleted playlist \"{pl['title']}\" (it can be restored)", actor=actor)
    return snap


def expand(user_id: str, keys: list[str]) -> list[dict]:
    """Turn artists/albums/shows/seasons into their tracks/episodes (in natural order); keep leaves."""
    srv = server(user_id)
    out: list[dict] = []
    for k in keys:
        mc = get_json(srv, f"/library/metadata/{int(k)}")
        m = (mc.get("Metadata") or [{}])[0]
        if m.get("type") in ("track", "episode", "movie", "clip", "photo"):
            out.append(normalize_item(m))
            continue
        # Albums answer /children with their tracks; /allLeaves is empty for them on PMS 1.43.
        path = "children" if m.get("type") in ("album", "season", "photoalbum") else "allLeaves"
        leaves = get_json(srv, f"/library/metadata/{int(k)}/{path}").get("Metadata", [])
        if not leaves and path == "allLeaves":
            leaves = get_json(srv, f"/library/metadata/{int(k)}/children").get("Metadata", [])
        out.extend(normalize_item(x) for x in leaves if x.get("type") in ("track", "episode", "movie", "clip", "photo"))
    return out


def smart_repair_options(user_id: str, key: str) -> dict:
    """For a smart playlist whose library is gone: which library it pointed at, and candidates."""
    pl = get_playlist(user_id, key)
    if not pl["smart"]:
        raise PlaylistError("Only smart playlists can be repaired this way.")
    from .plexdata import sections
    return {"content": pl.get("content"), "sections": sections(user_id)}


def smart_repoint(user_id: str, key: str, section_key: str, actor: str | None = None) -> None:
    """Point a smart playlist's rules at another library (for when its library was recreated)."""
    import re
    from urllib.parse import unquote
    pl = get_playlist(user_id, key)
    content = unquote(pl.get("content") or "")
    m = re.search(r"/library/sections/(\d+)/", content)
    if not pl["smart"] or not m:
        raise PlaylistError("This playlist doesn't have rules that can be repointed.")
    new_path = content.split("library://x/directory/", 1)[-1].replace(
        f"/library/sections/{m.group(1)}/", f"/library/sections/{int(section_key)}/", 1)
    srv = server(user_id)
    uri = f"server://{srv.machineIdentifier}/com.plexapp.plugins.library{new_path}"
    _req(srv, "PUT", f"/playlists/{int(key)}/items", {"uri": uri})
    db.log_activity(f"Pointed smart playlist \"{pl['title']}\" at library {section_key}", actor=actor)


def quote_path(p: str) -> str:
    return quote(p, safe="")
