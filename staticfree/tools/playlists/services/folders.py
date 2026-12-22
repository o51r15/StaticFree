"""Folder sync: keep Plex playlists in step with m3u/m3u8 files in one folder.

in:  the file is the master (MediaMonkey, MusicBee, foobar2000...). When it changes, the matching
     Plex playlist is updated. Lines that can't be matched with confidence are left out and counted.
out: a Plex playlist is written to the folder as m3u8 whenever it changes.
Only files inside the configured folder are ever read or written.
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from .... import db
from ....core import plex
from . import edit, exporter, formats, importer, planner
from .plexdata import PlaylistError, get_playlist, playlist_items

EXTS = (".m3u", ".m3u8")
MAX_FILES = 1000


DOCKER_FOLDER = Path("/playlists")


def root() -> Path | None:
    v = db.get_setting("playlists.folder")
    if v is None and Path("/.dockerenv").exists() and DOCKER_FOLDER.is_dir():
        v = str(DOCKER_FOLDER)      # never set: use the folder mounted for this in Docker
    v = (v or "").strip()
    if not v:
        return None
    p = Path(v)
    return p if p.is_dir() else None


def set_root(path: str) -> str:
    path = path.strip()
    if path and not Path(path).is_dir():
        raise PlaylistError("That folder doesn't exist (from where StaticFree runs).")
    db.set_setting("playlists.folder", path)
    return path


def default_root_hint() -> str:
    in_docker = bool(os.environ.get("STATICFREE_DOCKER")) or Path("/.dockerenv").exists()
    return "/playlists" if in_docker else str(Path.home() / "Music" / "Playlists")


def safe_path(name: str) -> Path:
    base = root()
    if base is None:
        raise PlaylistError("Choose the playlist folder first.")
    if not name or "\x00" in name:
        raise PlaylistError("Bad file name.")
    # Names come from list_files(), which always uses "/". A backslash is a separator on Windows but an
    # ordinary character on Linux, so refuse it everywhere and treat a name the same on every OS.
    if "\\" in name:
        raise PlaylistError("Only .m3u and .m3u8 files in the playlist folder can be used.")
    p = (base / name).resolve()
    if not p.is_relative_to(base.resolve()) or p.suffix.lower() not in EXTS:
        raise PlaylistError("Only .m3u and .m3u8 files in the playlist folder can be used.")
    return p


def list_files() -> list[dict]:
    base = root()
    if base is None:
        return []
    links = {r["file"]: dict(r) for r in db.query("SELECT * FROM folder_links")}
    out = []
    for p in sorted(base.rglob("*")):
        if len(out) >= MAX_FILES:
            break
        if not p.is_file() or p.suffix.lower() not in EXTS:
            continue
        rel = p.relative_to(base).as_posix()
        st = p.stat()
        out.append({"file": rel, "size": st.st_size, "mtime": st.st_mtime, "link": links.get(rel)})
    return out


def links() -> list[dict]:
    rows = [dict(r) for r in db.query("SELECT * FROM folder_links ORDER BY file")]
    for r in rows:
        r["user_title"] = plex.user_title(r["user"])
    return rows


def _taken(name: str) -> None:
    if db.query_one("SELECT id FROM folder_links WHERE file=?", (name,)):
        raise PlaylistError("That file is already synced.")


def add_in(user_id: str, name: str, actor: str | None = None) -> dict:
    safe_path(name)
    _taken(name)
    lid = db.execute("INSERT INTO folder_links(user, file, direction, created_at) VALUES(?,?,?,?)",
                     (user_id, name, "in", time.time()))
    db.log_activity(f"Syncing playlist file {name} into Plex for {plex.user_title(user_id)}", actor=actor)
    return run_one(dict(db.query_one("SELECT * FROM folder_links WHERE id=?", (lid,))))


def add_out(user_id: str, key: str, actor: str | None = None) -> dict:
    pl = get_playlist(user_id, key)
    name = exporter.safe_name(pl["title"]) + ".m3u8"
    if user_id != plex.OWNER:
        name = exporter.safe_name(plex.user_title(user_id)) + " - " + name
    p = safe_path(name)
    _taken(name)
    if p.exists():
        raise PlaylistError(f"A file named {name} is already in the folder. Rename or move it first.")
    lid = db.execute("INSERT INTO folder_links(user, file, direction, pl_key, created_at) VALUES(?,?,?,?,?)",
                     (user_id, name, "out", str(key), time.time()))
    db.log_activity(f"Writing \"{pl['title']}\" to the playlist folder as {name}", actor=actor)
    return run_one(dict(db.query_one("SELECT * FROM folder_links WHERE id=?", (lid,))))


def remove(link_id: int, actor: str | None = None) -> None:
    row = db.query_one("SELECT * FROM folder_links WHERE id=?", (int(link_id),))
    if row:
        db.execute("DELETE FROM folder_links WHERE id=?", (int(link_id),))
        db.log_activity(f"Stopped syncing playlist file {row['file']}", actor=actor)


def _write_atomic(p: Path, data: bytes) -> None:
    tmp = p.with_name(p.name + ".pmtmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)


def sync_in(row: dict, force: bool = False) -> str:
    p = safe_path(row["file"])
    if not p.exists():
        raise PlaylistError("The file is gone from the folder.")
    data = p.read_bytes()
    sig = hashlib.sha1(data).hexdigest()
    pl = None
    if row["pl_key"]:
        try:
            pl = get_playlist(row["user"], row["pl_key"])
        except PlaylistError:
            pl = None      # deleted in Plex: the file is the master, so make it again
    if pl and sig == row["last_sig"] and not force:
        return "unchanged"
    entries = formats.parse_m3u(data)
    if not entries:
        raise PlaylistError("The file has no entries.")
    res = importer.match_entries(row["user"], entries)
    keys = list(dict.fromkeys(r["key"] for r in res["rows"] if r["status"] == "matched" and r["key"]))
    if not keys:
        raise PlaylistError("Nothing in this file was found in the library.")
    if pl:
        edit.sync_to(row["user"], row["pl_key"], keys, f"Before syncing from {row['file']}")
    else:
        made = edit.create(row["user"], Path(row["file"]).stem, keys)
        db.execute("UPDATE folder_links SET pl_key=? WHERE id=?", (made["key"], row["id"]))
    unsure = len(entries) - len(keys)
    msg = f"{len(keys)} of {len(entries)} lines found" + (
        f"; {unsure} left out (use Import to check them)" if unsure else "")
    db.execute("UPDATE folder_links SET last_sig=?, message=? WHERE id=?", (sig, msg, row["id"]))
    return "synced"


def sync_out(row: dict, force: bool = False) -> str:
    try:
        keys = [it["key"] for it in playlist_items(row["user"], row["pl_key"])]
    except PlaylistError as e:
        raise PlaylistError("The playlist was deleted in Plex.") from e
    p = safe_path(row["file"])
    style = db.get_setting("playlists.folder_style", "plex") or "plex"
    sig = planner.keys_fingerprint(keys) + ":" + style
    if sig == row["last_sig"] and p.exists() and not force:
        return "unchanged"
    _, data, _ = exporter.export_one(row["user"], row["pl_key"], "m3u8", style,
                                     db.get_setting("playlists.folder_find", "") or "",
                                     db.get_setting("playlists.folder_replace", "") or "")
    _write_atomic(p, data)
    db.execute("UPDATE folder_links SET last_sig=?, message=? WHERE id=?",
               (sig, f"{len(keys)} items written", row["id"]))
    return "synced"


def run_one(row: dict, force: bool = False) -> dict:
    try:
        what = (sync_in if row["direction"] == "in" else sync_out)(row, force)
        db.execute("UPDATE folder_links SET status='ok', last_run=? WHERE id=?", (time.time(), row["id"]))
    except Exception as e:  # noqa: BLE001 - shown on the link, not raised
        msg = getattr(e, "user_message", None) or str(e)
        db.execute("UPDATE folder_links SET status='error', message=?, last_run=? WHERE id=?",
                   (msg, time.time(), row["id"]))
        what = "error"
    return {"result": what, "link": dict(db.query_one("SELECT * FROM folder_links WHERE id=?", (row["id"],)) or {})}


def run_all() -> dict:
    counts: dict[str, int] = {}
    if not plex.is_configured() or root() is None:
        return counts
    for row in db.query("SELECT * FROM folder_links"):
        what = run_one(dict(row))["result"]
        counts[what] = counts.get(what, 0) + 1
    if counts.get("synced"):
        db.log_activity(f"Folder sync updated {counts['synced']} playlist(s)")
    return counts
