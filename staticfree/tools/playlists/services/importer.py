"""Import: build a library index, match parsed lines against it, and describe the result for review."""
from __future__ import annotations

import threading
import time

from ....core import plex
from . import formats
from .formats import Entry
from .matcher import Index
from .plexdata import PlaylistError, get_json, normalize_item, sections, server

CACHE_TTL = 900
PAGE = 2000
_cache: dict[tuple[str, str], tuple[float, Index]] = {}
_lock = threading.Lock()


def _section_items(user_id: str, section_key: str, libtype: int, progress=None) -> list[dict]:
    srv = server(user_id)
    out: list[dict] = []
    start = 0
    while True:
        mc = get_json(srv, f"/library/sections/{int(section_key)}/all",
                      {"type": libtype, "includeGuids": 1, "X-Plex-Container-Start": start,
                       "X-Plex-Container-Size": PAGE}, timeout=120)
        batch = mc.get("Metadata", [])
        out.extend(normalize_item(m) for m in batch)
        start += len(batch)
        if progress:
            progress(start)
        if not batch or start >= int(mc.get("totalSize") or 0):
            return out


def library_index(user_id: str, kind: str, progress=None, refresh: bool = False) -> Index:
    """kind: 'music' (all tracks) or 'video' (all movies + episodes). Cached for 15 minutes."""
    key = (user_id, kind)
    with _lock:
        hit = _cache.get(key)
        if hit and not refresh and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
    items: list[dict] = []
    done = 0

    def tick(n):
        if progress:
            progress(done + n)
    for s in sections(user_id):
        if kind == "music" and s["kind"] == "music":
            items += _section_items(user_id, s["key"], 10, tick)
        elif kind == "video" and s["kind"] == "movie":
            items += _section_items(user_id, s["key"], 1, tick)
        elif kind == "video" and s["kind"] == "show":
            items += _section_items(user_id, s["key"], 4, tick)
        done = len(items)
    idx = Index(items)
    with _lock:
        _cache[key] = (time.time(), idx)
    return idx


def guess_kind(entries: list[Entry]) -> str:
    video = sum(1 for e in entries if e.kind in ("episode", "movie", "id"))
    exts_video = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv")
    video += sum(1 for e in entries if e.path and e.path.lower().endswith(exts_video))
    return "video" if video > len(entries) / 2 else "music"


def match_entries(user_id: str, entries: list[Entry], kind: str | None = None,
                  alias: dict[str, str] | None = None, progress=None) -> dict:
    kind = kind or guess_kind(entries)
    if progress:
        progress(0, len(entries) + 1, "Reading your library")
    idx = library_index(user_id, kind,
                        (lambda n: progress(0, len(entries) + 1, f"Reading your library ({n:,} items)")) if progress else None)
    rows = []
    unresolved: dict[str, int] = {}
    for n, e in enumerate(entries):
        r = idx.match(e, alias)
        if r.method == "show" and e.show:
            unresolved[e.show] = unresolved.get(e.show, 0) + 1
        rows.append({"line": e.line, "raw": e.raw, **r.to_dict(),
                     "item": _brief(idx.items.get(r.key)) if r.key else None,
                     "candidates": [_brief(idx.items[c["key"]]) | {"score": c["score"]} for c in (r.candidates or [])
                                    if c.get("key") in idx.items]})
        if progress and n % 50 == 0:
            progress(n + 1, len(entries) + 1, "Matching")
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("matched", "review", "missing")}
    return {"kind": kind, "rows": rows, "counts": counts,
            "unresolved_shows": [{"name": k, "lines": v} for k, v in unresolved.items()]}


def _brief(it: dict | None) -> dict | None:
    if not it:
        return None
    return {k: it.get(k) for k in ("key", "type", "title", "artist", "album", "show", "season", "episode", "year",
                                   "duration", "thumb", "file") if it.get(k) is not None}


def show_names(user_id: str) -> list[dict]:
    idx = library_index(user_id, "video")
    out = []
    for n, keys in idx.shows.items():
        it = idx.items[keys[0]]
        out.append({"id": n, "title": it.get("show")})
    return sorted(out, key=lambda x: x["title"].lower())


# --- other servers --------------------------------------------------------------------

def other_servers() -> list[dict]:
    """The owner's other Plex servers (for 'import from another server')."""
    from ....core.plexauth import owned_servers
    acct_token = plex.admin_account().authToken
    cfg = plex.server_config()
    return [s for s in owned_servers(acct_token) if s["machine_id"] != cfg.machine_id]


def _remote(machine_id: str):
    s = next((x for x in other_servers() if x["machine_id"] == machine_id), None)
    if not s:
        raise PlaylistError("That server isn't on your Plex account any more.")
    _, srv = plex.pick_connection(s["connections"], s["token"])
    return srv


def remote_playlists(machine_id: str) -> list[dict]:
    srv = _remote(machine_id)
    mc = get_json(srv, "/playlists")
    return [{"key": str(m["ratingKey"]), "title": m.get("title"), "count": m.get("leafCount"),
             "type": m.get("playlistType"), "smart": bool(m.get("smart"))} for m in mc.get("Metadata", [])]


def remote_entries(machine_id: str, key: str) -> tuple[str, list[Entry]]:
    srv = _remote(machine_id)
    mc = get_json(srv, f"/playlists/{int(key)}")
    title = (mc.get("Metadata") or [{}])[0].get("title", "Imported")
    items = get_json(srv, f"/playlists/{int(key)}/items", {"includeGuids": 1}).get("Metadata", [])
    entries = []
    for n, m in enumerate(items, 1):
        it = normalize_item(m)
        e = Entry(line=n, raw=formats._line_label(it), path=it.get("file"), artist=it.get("artist"),
                  title=it.get("title"), duration_ms=it.get("duration"), kind=it.get("type"),
                  show=it.get("show"), season=it.get("season"), episode=it.get("episode"), year=it.get("year"))
        e.ids = {**formats.external_ids(it), **({"guid": it["guid"]} if it.get("guid") else {})}
        entries.append(e)
    return title, entries
