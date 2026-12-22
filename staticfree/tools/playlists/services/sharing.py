"""Sharing playlists with other people on the server.

Plex only lets Home users see the owner's playlists, so for Friends the only way is a real copy in
their account. A *linked* copy is re-synced whenever the original changes (checked on a schedule),
so friends always have the current version. Their own edits to a linked copy are overwritten.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from urllib.parse import unquote

from .... import db
from ....core import plex
from . import edit, planner
from .plexdata import PlaylistError, get_playlist, playlist_items, sections, server

log = logging.getLogger("staticfree.playlists.sharing")


def _smart_uri(user_id: str, content: str) -> str:
    path = unquote(content or "").split("library://x/directory/", 1)[-1]
    if not path.startswith("/library/"):
        raise PlaylistError("This smart playlist's rules can't be copied.")
    return f"server://{server(user_id).machineIdentifier}/com.plexapp.plugins.library{path}"


def visible_sections(user_id: str) -> set[str]:
    """Library sections this person can see on the server."""
    return {str(s["key"]) for s in sections(user_id)}


def _smart_section(content: str | None) -> str | None:
    m = re.search(r"/library/sections/(\d+)/", unquote(content or ""))
    return m.group(1) if m else None


def access(src_user: str, src_key: str, targets: list[str]) -> dict[str, dict]:
    """For each person: how much of the playlist they could see, and which libraries they're missing.
    {user: {total, available, missing: [library titles], error}}"""
    pl = get_playlist(src_user, src_key)
    names = {str(s["key"]): s["title"] for s in sections(src_user)}
    if pl["smart"]:
        sec = _smart_section(pl.get("content"))
        per_section = {sec: pl["count"]} if sec else {}
    else:
        per_section = {}
        for it in playlist_items(src_user, src_key):
            per_section[it.get("section") or ""] = per_section.get(it.get("section") or "", 0) + 1
    total = sum(per_section.values())
    out = {}
    for t in targets:
        try:
            vis = visible_sections(t)
        except Exception as e:  # noqa: BLE001 - e.g. a Friend whose share was just removed
            out[t] = {"total": total, "available": 0, "missing": [], "error": getattr(e, "user_message", None) or str(e)}
            continue
        missing = [s for s in per_section if s and s not in vis]
        out[t] = {"total": total, "available": total - sum(per_section[s] for s in missing),
                  "missing": sorted(names.get(s, f"library {s}") for s in missing), "error": None}
    return out


def _no_access_message(who: str, missing: list[str]) -> str:
    libs = " and ".join(missing) if missing else "these libraries"
    return (f"{who} can't see anything in this playlist: {libs} isn't shared with them. "
            f"Share it with them in Plex first (plex.tv → Settings → Manage Library Access).")


def copy_to(src_user: str, src_key: str, dst_user: str, title: str | None = None, actor: str | None = None) -> dict:
    """Create a copy of a playlist in another user's account. Returns {key, count, skipped}.
    Refuses (instead of leaving them an empty, dead playlist) when they can't see any of it."""
    pl = get_playlist(src_user, src_key)
    title = (title or (pl["title"] + " (copy)" if src_user == dst_user else pl["title"])).strip()
    acc = access(src_user, src_key, [dst_user])[dst_user]
    if acc["error"]:
        raise PlaylistError(f"Couldn't reach {plex.user_title(dst_user)}'s view of the server: {acc['error']}")
    if acc["available"] == 0:
        raise PlaylistError(_no_access_message(plex.user_title(dst_user), acc["missing"]))
    if pl["smart"]:
        # A smart playlist is just rules: give them the same rules, Plex fills it for them.
        srv = server(dst_user)
        ptype = {"music": "audio"}.get(pl["type"], pl["type"])
        r = srv._session.post(srv.url("/playlists"), timeout=60,
                              params={"type": ptype, "title": title, "smart": 1,
                                      "uri": _smart_uri(dst_user, pl.get("content"))},
                              headers={"X-Plex-Token": srv._token, "Accept": "application/json"})
        if r.status_code >= 400:
            raise PlaylistError(f"Plex refused to create the smart playlist for them (error {r.status_code}).")
        key = str((r.json().get("MediaContainer", {}).get("Metadata") or [{}])[0].get("ratingKey"))
        return {"key": key, "count": None, "skipped": 0, "smart": True}
    items = playlist_items(src_user, src_key)
    keys = [it["key"] for it in items]
    if not keys:
        raise PlaylistError("The playlist is empty, so there's nothing to share.")
    vis = visible_sections(dst_user)
    mine = [it["key"] for it in items if not it.get("section") or it["section"] in vis]   # only what they can see
    res = edit.create(dst_user, title, mine, pl["summary"], actor=actor)
    got = len(playlist_items(dst_user, res["key"]))
    if got == 0:   # Plex accepted none of it after all: don't leave a dead playlist behind
        edit.delete(dst_user, res["key"], actor)
        raise PlaylistError(_no_access_message(plex.user_title(dst_user), acc["missing"]))
    return {"key": res["key"], "count": got, "skipped": len(keys) - got, "missing": acc["missing"], "smart": False,
            "fp": planner.keys_fingerprint(keys)}


def share(src_user: str, src_key: str, targets: list[str], linked: bool, actor: str | None = None,
          progress=None) -> list[dict]:
    pl = get_playlist(src_user, src_key)
    results = []
    for n, dst in enumerate(targets):
        if progress:
            progress(n, len(targets), f"Copying to {plex.user_title(dst)}")
        try:
            existing = db.query_one("SELECT * FROM links WHERE src_user=? AND src_key=? AND dst_user=? AND status!='removed'",
                                    (src_user, str(src_key), dst))
            if existing:
                sync_link(dict(existing), force=True)
                results.append({"user": dst, "ok": True, "key": existing["dst_key"], "updated": True})
                continue
            r = copy_to(src_user, src_key, dst, actor=actor)
            if linked and not r["smart"]:
                db.execute("INSERT INTO links(src_user, src_key, dst_user, dst_key, title, src_updated, src_fp, "
                           "last_synced, created_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(src_user, src_key, dst_user) "
                           "DO UPDATE SET dst_key=excluded.dst_key, status='ok', message=NULL, "
                           "src_updated=excluded.src_updated, src_fp=excluded.src_fp, last_synced=excluded.last_synced",
                           (src_user, str(src_key), dst, r["key"], pl["title"], pl["updated"], r["fp"],
                            time.time(), time.time()))
            results.append({"user": dst, "ok": True, **r})
        except Exception as e:  # noqa: BLE001 - report per person, keep going
            log.warning("share %s -> %s failed: %s", src_key, dst, e)
            results.append({"user": dst, "ok": False, "error": getattr(e, "user_message", None) or str(e)})
    db.log_activity(f"Copied \"{pl['title']}\" to "
                    + ", ".join(plex.user_title(r["user"]) for r in results if r["ok"])
                    + (" (kept updated)" if linked else ""), actor=actor)
    return results


def links_for(src_user: str | None = None, src_key: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM links WHERE 1=1", []
    if src_user is not None:
        sql += " AND src_user=?"
        args.append(src_user)
    if src_key is not None:
        sql += " AND src_key=?"
        args.append(str(src_key))
    rows = [dict(r) for r in db.query(sql + " ORDER BY title, dst_user", tuple(args))]
    for r in rows:
        r["dst_title"] = plex.user_title(r["dst_user"])
        r["src_title"] = plex.user_title(r["src_user"])
    return rows


def managed_keys(user_id: str) -> set[str]:
    """Playlists in this user's account that StaticFree keeps in sync (shown as 'managed')."""
    return {r["dst_key"] for r in db.query("SELECT dst_key FROM links WHERE dst_user=? AND status!='removed'", (user_id,))}


def unlink(link_id: int, delete_copy: bool, actor: str | None = None) -> None:
    row = db.query_one("SELECT * FROM links WHERE id=?", (int(link_id),))
    if not row:
        raise PlaylistError("That share doesn't exist any more.")
    if delete_copy and row["dst_key"]:
        with contextlib.suppress(PlaylistError):  # already gone is fine
            edit.delete(row["dst_user"], row["dst_key"], actor)
    db.execute("DELETE FROM links WHERE id=?", (int(link_id),))
    db.log_activity(f"Stopped syncing \"{row['title']}\" to {plex.user_title(row['dst_user'])}"
                    + (" and removed their copy" if delete_copy else ""), actor=actor)


def sync_link(link: dict, force: bool = False) -> str:
    """Bring one linked copy up to date. Returns what happened."""
    try:
        src = get_playlist(link["src_user"], link["src_key"])
    except PlaylistError:
        db.execute("UPDATE links SET status='error', message=? WHERE id=?",
                   ("The original playlist was deleted.", link["id"]))
        return "source-gone"
    try:
        dst = get_playlist(link["dst_user"], link["dst_key"])
    except PlaylistError:
        db.execute("UPDATE links SET status='removed', message=? WHERE id=?",
                   (f"{plex.user_title(link['dst_user'])} deleted their copy, so it is no longer synced.", link["id"]))
        return "removed"
    except PermissionError as e:
        db.execute("UPDATE links SET status='error', message=? WHERE id=?", (str(e), link["id"]))
        return "no-access"
    # Compare the actual item list, not just updatedAt (which may not change on a reorder).
    src_items = playlist_items(link["src_user"], link["src_key"])
    target = [it["key"] for it in src_items]
    prog = db.query_one("SELECT master FROM progress WHERE user=? AND pl_key=?", (link["src_user"], str(link["src_key"])))
    if prog:   # the original hides what its owner watched; copies get the full list
        target = json.loads(prog["master"])
    fp = planner.keys_fingerprint(target)
    if not force and fp == link.get("src_fp") and dst["title"] == src["title"] and link["status"] == "ok":
        return "unchanged"
    # Only items this person can see can be in their copy (their library access may have changed).
    section_of = {it["key"]: it.get("section") for it in src_items}
    vis = visible_sections(link["dst_user"])
    theirs = [k for k in target if not section_of.get(k) or section_of[k] in vis]
    if target and not theirs:
        acc = access(link["src_user"], link["src_key"], [link["dst_user"]])[link["dst_user"]]
        db.execute("UPDATE links SET status='error', message=? WHERE id=?",
                   (_no_access_message(plex.user_title(link["dst_user"]), acc["missing"])
                    + " Their copy was left as it was.", link["id"]))
        return "no-access"
    res = edit.sync_to(link["dst_user"], link["dst_key"], theirs, "Before syncing from the original") if theirs else {}
    if dst["title"] != src["title"] or dst["summary"] != src["summary"]:
        edit.edit_details(link["dst_user"], link["dst_key"], title=src["title"], summary=src["summary"])
    skipped = len(target) - len(theirs) + (res.get("skipped", 0) if res else 0)
    if not target:
        msg = "The original is empty, so their copy was left as it was."
    else:
        msg = f"{skipped} items aren't available to them" if skipped else None
    db.execute("UPDATE links SET status='ok', message=?, src_updated=?, src_fp=?, last_synced=?, title=? WHERE id=?",
               (msg, src["updated"], fp, time.time(), src["title"], link["id"]))
    return "synced"


def sync_all() -> dict:
    """Scheduled: refresh every linked copy whose original changed."""
    counts: dict[str, int] = {}
    if not plex.is_configured():
        return counts
    for row in db.query("SELECT * FROM links WHERE status IN ('ok','error')"):
        try:
            what = sync_link(dict(row))
        except Exception as e:  # noqa: BLE001
            log.warning("sync link %s failed: %s", row["id"], e)
            db.execute("UPDATE links SET status='error', message=? WHERE id=?",
                       (getattr(e, "user_message", None) or str(e), row["id"]))
            what = "error"
        counts[what] = counts.get(what, 0) + 1
    if counts.get("synced"):
        db.log_activity(f"Synced {counts['synced']} shared playlist copies")
    return counts
