"""Export one playlist (m3u8 / CSV / JSON) or a zip backup of many."""
from __future__ import annotations

import io
import re
import time
import zipfile

from . import formats
from .plexdata import get_json, get_playlist, list_playlists, playlist_items, server

PATH_STYLES = ("plex", "relative", "replace")


def library_roots(user_id: str) -> list[str]:
    mc = get_json(server(user_id), "/library/sections")
    roots = [loc["path"] for s in mc.get("Directory", []) for loc in s.get("Location", []) if loc.get("path")]
    return sorted(roots, key=len, reverse=True)


def path_function(user_id: str, style: str, find: str = "", replace: str = ""):
    if style == "relative":
        roots = [r.replace("\\", "/").rstrip("/") + "/" for r in library_roots(user_id)]

        def rel(it):
            f = (it.get("file") or "").replace("\\", "/")
            for r in roots:
                if f.lower().startswith(r.lower()):
                    return f[len(r):]
            return it.get("file")
        return rel
    if style == "replace":
        return lambda it: formats.rewrite_path(it["file"], find, replace) if it.get("file") else None
    return lambda it: it.get("file")


def safe_name(title: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title).strip(" .")
    return re.sub(r"\s+", " ", s)[:120] or "playlist"


def export_one(user_id: str, key: str, fmt: str, style: str = "plex", find: str = "", replace: str = "") -> tuple[str, bytes, str]:
    pl = get_playlist(user_id, key)
    items = playlist_items(user_id, key)
    name = safe_name(pl["title"])
    if fmt == "csv":
        return f"{name}.csv", formats.to_csv(items).encode("utf-8-sig"), "text/csv"
    if fmt == "json":
        return f"{name}.json", formats.to_json(pl, items).encode("utf-8"), "application/json"
    text = formats.to_m3u8(items, path_function(user_id, style, find, replace))
    return f"{name}.m3u8", text.encode("utf-8"), "audio/x-mpegurl"


def backup_zip(user_ids: list[tuple[str, str]], progress=None) -> bytes:
    """user_ids: (id, display name). Each user's playlists go in their own folder as JSON + m3u8."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        n = 0
        for uid, uname in user_ids:
            folder = safe_name(uname)
            for pl in list_playlists(uid):
                try:
                    items = playlist_items(uid, pl["key"])
                except Exception:  # noqa: BLE001 - a broken smart playlist shouldn't stop the backup
                    items = []
                base = f"{folder}/{safe_name(pl['title'])}-{pl['key']}"
                z.writestr(base + ".json", formats.to_json(pl, items))
                z.writestr(base + ".m3u8", formats.to_m3u8(items, lambda it: it.get("file")))
                n += 1
                if progress:
                    progress(n, None, f"Saved {n} playlists")
        z.writestr("README.txt", "StaticFree playlist backup, " + time.strftime("%Y-%m-%d %H:%M") +
                   ".\nRe-import a .json file from Playlists > Import to restore it.\n")
    return buf.getvalue()
