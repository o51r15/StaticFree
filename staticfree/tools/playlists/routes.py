"""Playlist manager pages and JSON API."""
from __future__ import annotations

import logging
import re
import secrets
import time

from flask import Response, abort, g, jsonify, render_template, request

from ... import db
from ...core import jobs, plex
from . import bp
from .services import (
    autosort,
    edit,
    exporter,
    folders,
    formats,
    health,
    housekeeping,
    importer,
    planner,
    plexdata,
    progress,
    sharing,
    smart,
    snapshots,
    suggest,
)
from .services.plexdata import PlaylistError

log = logging.getLogger("staticfree.playlists")


def current_user() -> str:
    """Whose playlists we're working on. Admins can pick anyone; others only themselves."""
    if g.account["is_admin"]:
        uid = request.args.get("user") or (request.get_json(silent=True) or {}).get("user") or plex.OWNER
        if uid != plex.OWNER and not str(uid).isdigit():
            abort(400, description="Unknown user.")
        return str(uid)
    return str(g.account["id"])


@bp.errorhandler(PlaylistError)
def _playlist_error(e: PlaylistError):
    return jsonify(error=e.user_message), 400


@bp.errorhandler(PermissionError)
def _perm_error(e: PermissionError):
    return jsonify(error=str(e)), 403


# --- pages -----------------------------------------------------------------------

@bp.get("/")
def index():
    return render_template("playlists/index.html", is_admin=bool(g.account["is_admin"]))


@bp.get("/<int:key>")
def editor(key: int):
    return render_template("playlists/editor.html", key=str(key), user=current_user(),
                           is_admin=bool(g.account["is_admin"]), kind="")


@bp.get("/new")
def new_playlist():
    """A draft playlist that only exists in the browser until the first save (Plex can't store empty ones)."""
    kind = request.args.get("type", "music")
    if kind not in ("music", "video", "photo"):
        kind = "music"
    return render_template("playlists/editor.html", key="", user=current_user(),
                           is_admin=bool(g.account["is_admin"]), kind=kind,
                           title=(request.args.get("title") or "").strip()[:200])


# --- read API ----------------------------------------------------------------------

@bp.get("/api/list")
def api_list():
    uid = current_user()
    pls = plexdata.list_playlists(uid)
    sources = {r["dst_key"]: r for r in db.query(
        "SELECT dst_key, src_user, title FROM links WHERE dst_user=? AND status!='removed'", (uid,))}
    copies: dict[str, int] = {}
    for r in db.query("SELECT src_key, COUNT(*) n FROM links WHERE src_user=? AND status!='removed' GROUP BY src_key",
                      (uid,)):
        copies[r["src_key"]] = r["n"]
    in_folder = {r["pl_key"]: r["folder_id"] for r in db.query("SELECT pl_key, folder_id FROM folder_items WHERE user=?", (uid,))}
    kept = {r["pl_key"] for r in db.query("SELECT pl_key FROM autosort WHERE user=?", (uid,))}
    for p in pls:
        p["folder"] = in_folder.get(p["key"])
        p["kept_sorted"] = p["key"] in kept
        src = sources.get(p["key"])
        p["managed"] = bool(src)
        p["follows"] = (f"Updates from \"{src['title']}\"" if src["src_user"] == uid else
                        f"Updates from {plex.user_title(src['src_user'])}'s \"{src['title']}\"") if src else None
        p["shared_with"] = copies.get(p["key"], 0)
    return jsonify(playlists=pls)


@bp.get("/api/pl/<int:key>")
def api_playlist(key: int):
    uid = current_user()
    pl = plexdata.get_playlist(uid, str(key))
    try:
        items = plexdata.playlist_items(uid, str(key))
        error = None
    except PlaylistError as e:
        items, error = [], e.user_message
    src = db.query_one("SELECT src_user, title FROM links WHERE dst_user=? AND dst_key=? AND status!='removed'",
                       (uid, str(key)))
    pl["managed_from"] = None if not src else (
        f"\"{src['title']}\"" if src["src_user"] == uid else f"{plex.user_title(src['src_user'])}'s \"{src['title']}\"")
    pl["progress"] = progress.status(uid, str(key))
    pl["rules"] = smart.rules_for(uid, str(key))
    pl["autosort"] = autosort.status(uid, str(key))
    return jsonify(playlist=pl, items=items, error=error,
                   fingerprint=planner.keys_fingerprint([it["key"] for it in items]))


@bp.get("/api/sections")
def api_sections():
    return jsonify(sections=plexdata.sections(current_user()))


@bp.get("/api/search")
def api_search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify(results=[])
    return jsonify(results=plexdata.search(current_user(), q, request.args.get("section") or None))


@bp.get("/api/children/<int:key>")
def api_children(key: int):
    return jsonify(items=plexdata.children(current_user(), str(key)))


@bp.get("/api/section/<int:key>")
def api_section(key: int):
    start = max(0, request.args.get("start", 0, type=int))
    size = min(500, max(1, request.args.get("size", 100, type=int)))
    return jsonify(plexdata.section_items(current_user(), str(key), start, size))


# --- write API -------------------------------------------------------------------------

def _body() -> dict:
    return request.get_json(silent=True) or {}


def _num(value, typ):
    try:
        return typ(value or 0)
    except (TypeError, ValueError):
        abort(400, description="That number doesn't look right.")


def _keys(values) -> list[str]:
    if not isinstance(values, list) or not all(str(v).isdigit() for v in values):
        abort(400, description="Bad item list.")
    return [str(v) for v in values]


@bp.post("/api/pl/<int:key>/sync")
def api_sync(key: int):
    """Make the playlist match the list the user built in the editor (runs as a job)."""
    uid, body, actor = current_user(), _body(), g.account["title"]
    target = _keys(body.get("target"))
    base = body.get("base")
    reason = str(body.get("reason") or "Edited")[:80]
    pl = plexdata.get_playlist(uid, str(key))
    job_id = jobs.submit("sync", f"Saving \"{pl['title']}\"",
                         lambda job: edit.sync_to(uid, str(key), target, reason, base, job.progress, actor),
                         lock_key=f"pl:{uid}:{key}")
    return jsonify(job=job_id)


@bp.post("/api/create")
def api_create():
    uid, body, actor = current_user(), _body(), g.account["title"]
    keys = _keys(body.get("keys"))
    title = str(body.get("title") or "").strip()[:200]
    job_id = jobs.submit("create", f"Creating \"{title}\"",
                         lambda job: edit.create(uid, title, keys, str(body.get("summary") or ""), actor))
    return jsonify(job=job_id)


@bp.post("/api/pl/<int:key>/details")
def api_details(key: int):
    body = _body()
    edit.edit_details(current_user(), str(key), body.get("title"), body.get("summary"), g.account["title"])
    return jsonify(ok=True)


@bp.post("/api/pl/<int:key>/poster")
def api_poster(key: int):
    f = request.files.get("file")
    if not f:
        abort(400, description="Choose an image.")
    data = f.read()
    if len(data) > 15 * 1024 * 1024 or not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
                                            or data[:4] == b"RIFF"):
        abort(400, description="Use a JPG, PNG or WebP image under 15 MB.")
    edit.upload_poster(current_user(), str(key), data)
    return jsonify(ok=True)


@bp.delete("/api/pl/<int:key>")
def api_delete(key: int):
    snap = edit.delete(current_user(), str(key), g.account["title"])
    return jsonify(ok=True, snapshot=snap)


@bp.post("/api/pl/<int:key>/copy")
def api_copy(key: int):
    """Duplicate a playlist (also how a smart playlist becomes a regular one)."""
    uid, body, actor = current_user(), _body(), g.account["title"]
    pl = plexdata.get_playlist(uid, str(key))
    items = plexdata.playlist_items(uid, str(key))
    title = str(body.get("title") or f"{pl['title']} (copy)").strip()[:200]
    keys = [it["key"] for it in items]
    job_id = jobs.submit("create", f"Copying \"{pl['title']}\"",
                         lambda job: edit.create(uid, title, keys, pl["summary"], actor))
    return jsonify(job=job_id)


@bp.post("/api/expand")
def api_expand():
    keys = _keys(_body().get("keys"))
    if len(keys) > 500:
        abort(400, description="Pick fewer items at once.")
    return jsonify(items=edit.expand(current_user(), keys))


@bp.get("/api/pl/<int:key>/history")
def api_history(key: int):
    return jsonify(history=snapshots.history(current_user(), str(key)))


@bp.post("/api/pl/<int:key>/restore/<int:snap_id>")
def api_restore(key: int, snap_id: int):
    uid, actor = current_user(), g.account["title"]
    snap = snapshots.load(snap_id)
    if not snap or snap["plex_user"] != uid or snap["playlist_key"] != str(key):
        abort(404, description="That saved version doesn't exist.")
    target = [it["key"] for it in snap["items"]]
    job_id = jobs.submit("sync", f"Restoring \"{snap['title']}\"",
                         lambda job: edit.sync_to(uid, str(key), target, "Before restoring an older version",
                                                  None, job.progress, actor),
                         lock_key=f"pl:{uid}:{key}")
    return jsonify(job=job_id)


@bp.get("/api/deleted")
def api_deleted():
    return jsonify(deleted=snapshots.deleted(current_user()))


@bp.post("/api/deleted/<int:snap_id>/restore")
def api_restore_deleted(snap_id: int):
    uid, actor = current_user(), g.account["title"]
    snap = snapshots.load(snap_id)
    if not snap or snap["plex_user"] != uid or snap["reason"] != "Deleted":
        abort(404, description="That deleted playlist can't be found.")

    def run(job):
        res = edit.create(uid, snap["title"], [it["key"] for it in snap["items"]],
                          snap["meta"].get("summary", ""), actor)
        db.execute("UPDATE snapshots SET reason='Deleted (restored)' WHERE id=?", (snap_id,))
        return res
    return jsonify(job=jobs.submit("create", f"Restoring \"{snap['title']}\"", run))


@bp.get("/api/pl/<int:key>/smart-repair")
def api_smart_repair(key: int):
    return jsonify(edit.smart_repair_options(current_user(), str(key)))


@bp.post("/api/pl/<int:key>/smart-repair")
def api_smart_repair_do(key: int):
    section = str(_body().get("section", ""))
    if not section.isdigit():
        abort(400, description="Pick a library.")
    edit.smart_repoint(current_user(), str(key), section, g.account["title"])
    return jsonify(ok=True)


# --- housekeeping -------------------------------------------------------------------------

@bp.post("/api/dupes")
def api_dupes():
    """Likely-duplicate groups in the list the editor currently holds (may include unsaved edits)."""
    items = _body().get("items")
    if not isinstance(items, list) or len(items) > 50000:
        abort(400, description="Bad item list.")
    return jsonify(groups=housekeeping.find_duplicates(items))


@bp.post("/api/pl/<int:key>/split")
def api_split(key: int):
    uid, body, actor = current_user(), _body(), g.account["title"]
    hours, count = _num(body.get("hours"), float), _num(body.get("count"), int)
    if not (0 < hours <= 1000) and not (0 < count <= 100000):
        abort(400, description="Enter a length in hours or a number of items.")
    pl = plexdata.get_playlist(uid, str(key))

    def run(job):
        items = plexdata.playlist_items(uid, str(key))
        chunks = housekeeping.split(items, max_ms=int(hours * 3600000) or None, max_count=count or None)
        if len(chunks) < 2:
            raise PlaylistError("The playlist already fits in one part, so nothing was split.")
        made = []
        for n, chunk in enumerate(chunks, 1):
            job.progress(n - 1, len(chunks), f"Creating part {n} of {len(chunks)}")
            made.append(edit.create(uid, f"{pl['title']} ({n} of {len(chunks)})", [i["key"] for i in chunk],
                                    actor=actor)["key"])
        return {"created": made}
    return jsonify(job=jobs.submit("split", f"Splitting \"{pl['title']}\"", run))


@bp.post("/api/merge")
def api_merge():
    uid, body, actor = current_user(), _body(), g.account["title"]
    keys = _keys(body.get("playlists"))
    title = str(body.get("title") or "").strip()[:200]
    if len(keys) < 2 or not title:
        abort(400, description="Pick at least two playlists and a name.")
    likely = bool(body.get("dedupe"))

    def run(job):
        lists = []
        for n, k in enumerate(keys):
            job.progress(n, len(keys) + 1, "Reading playlists")
            lists.append(plexdata.playlist_items(uid, k))
        merged = housekeeping.merge(lists, drop_likely_duplicates=likely)
        return edit.create(uid, title, [i["key"] for i in merged], actor=actor) | {"count": len(merged)}
    return jsonify(job=jobs.submit("merge", f"Merging into \"{title}\"", run))


@bp.post("/api/mix")
def api_mix():
    """A TV-channel style playlist: several shows interleaved, each show staying in episode order."""
    uid, body, actor = current_user(), _body(), g.account["title"]
    shows = _keys(body.get("shows"))
    title = str(body.get("title") or "").strip()[:200]
    block = max(1, min(10, _num(body.get("block"), int) or 1))
    unwatched = bool(body.get("unwatched"))
    if len(shows) < 2 or not title:
        abort(400, description="Pick at least two shows and a name.")

    def run(job):
        per_show = []
        for n, s in enumerate(shows):
            job.progress(n, len(shows) + 1, "Reading episodes")
            eps = [e for e in edit.expand(uid, [s]) if e["type"] == "episode"]
            eps.sort(key=lambda e: (e.get("season") or 0, e.get("episode") or 0))
            if unwatched:
                eps = [e for e in eps if not e["watched"]]
            per_show.append(eps)
        mixed = housekeeping.interleave(per_show, block)
        if not mixed:
            raise PlaylistError("Those shows have no episodes to add.")
        return edit.create(uid, title, [i["key"] for i in mixed], actor=actor) | {"count": len(mixed)}
    return jsonify(job=jobs.submit("mix", f"Mixing \"{title}\"", run))


@bp.post("/api/bulk-delete")
def api_bulk_delete():
    uid, actor = current_user(), g.account["title"]
    keys = _keys(_body().get("playlists"))
    done = []
    for k in keys[:200]:
        edit.delete(uid, k, actor)
        done.append(k)
    return jsonify(deleted=done)


# --- sharing ------------------------------------------------------------------------------

def _require_admin():
    if not g.account["is_admin"]:
        abort(403, description="Only the server owner can do this.")


@bp.post("/api/pl/<int:key>/share")
def api_share(key: int):
    _require_admin()
    uid, body, actor = current_user(), _body(), g.account["title"]
    targets = list(dict.fromkeys(str(t) for t in (body.get("users") or []) if str(t) == plex.OWNER or str(t).isdigit()))
    if not targets:
        abort(400, description="Pick at least one person.")
    linked = bool(body.get("linked", True))
    pl = plexdata.get_playlist(uid, str(key))
    job_id = jobs.submit("share", f"Copying \"{pl['title']}\"",
                         lambda job: {"results": sharing.share(uid, str(key), targets, linked, actor, job.progress)},
                         lock_key=f"share:{uid}:{key}")
    return jsonify(job=job_id)


@bp.get("/api/pl/<int:key>/access")
def api_access(key: int):
    """What each other person could actually see of this playlist (shown before sharing)."""
    _require_admin()
    uid = current_user()
    return jsonify(access=sharing.access(uid, str(key), [u["id"] for u in plex.list_users()]))


@bp.get("/api/pl/<int:key>/links")
def api_links(key: int):
    return jsonify(links=sharing.links_for(current_user(), str(key)))


@bp.get("/api/links")
def api_all_links():
    _require_admin()
    return jsonify(links=sharing.links_for())


@bp.post("/api/links/<int:link_id>/sync")
def api_link_sync(link_id: int):
    _require_admin()
    row = db.query_one("SELECT * FROM links WHERE id=?", (link_id,))
    if not row:
        abort(404)
    job_id = jobs.submit("share", f"Syncing \"{row['title']}\"",
                         lambda job: {"result": sharing.sync_link(dict(row), force=True)},
                         lock_key=f"pl:{row['dst_user']}:{row['dst_key']}")
    return jsonify(job=job_id)


@bp.post("/api/links/<int:link_id>/remove")
def api_link_remove(link_id: int):
    _require_admin()
    sharing.unlink(link_id, bool(_body().get("delete_copy")), g.account["title"])
    return jsonify(ok=True)


@bp.post("/api/links/sync-all")
def api_links_sync_all():
    _require_admin()
    return jsonify(job=jobs.submit("share", "Syncing all shared playlists", lambda job: sharing.sync_all()))


# --- import -------------------------------------------------------------------------------

@bp.get("/import")
def import_page():
    return render_template("playlists/import.html", user=current_user(), is_admin=bool(g.account["is_admin"]))


@bp.post("/api/import/match")
def api_import_match():
    """Parse uploaded files / pasted text / a playlist on another server, then match it (as a job).
    Multipart: files[]; or JSON: {text} | {server, playlist}; optional alias {name: show-id}, kind."""
    uid = current_user()
    sources: list[tuple[str, list]] = []
    alias: dict = {}
    kind = None
    if request.files:
        import json as _json
        try:
            alias = dict(_json.loads(request.form.get("alias") or "{}"))
        except (ValueError, TypeError):
            alias = {}
        kind = request.form.get("kind") or None
        for f in request.files.getlist("files")[:50]:
            data = f.read()
            name = (f.filename or "Imported").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            stem = name.rsplit(".", 1)[0]
            try:
                if name.lower().endswith((".xml", ".plist")) or formats.looks_like_itunes(data):
                    # An iTunes/Apple Music library holds many playlists; each becomes its own source.
                    sources.extend(formats.parse_itunes_library(data))
                    continue
                if name.lower().endswith(".json"):
                    meta, entries = formats.parse_json(data)
                    stem = meta.get("title") or stem
                elif name.lower().endswith((".csv", ".tsv", ".txt")):
                    entries = formats.parse_watchorder(formats.decode(data))
                else:
                    entries = formats.parse_m3u(data)
            except ValueError as e:
                abort(400, description=f"{name}: {e}")
            sources.append((stem, entries))
    else:
        body = _body()
        alias = body.get("alias") or {}
        kind = body.get("kind") or None
        if body.get("text"):
            sources.append((str(body.get("title") or "Imported list")[:200], formats.parse_watchorder(str(body["text"]))))
        elif body.get("server") and body.get("playlist"):
            _require_admin()       # the owner's other servers, read with the owner's sign-in: like /api/servers
            title, entries = importer.remote_entries(str(body["server"]), str(body["playlist"]))
            sources.append((title, entries))
    sources = [(n, e) for n, e in sources if e]
    if not sources:
        abort(400, description="Nothing to import was found in that.")
    if len(sources) > 100:
        abort(400, description=f"That has {len(sources)} playlists. StaticFree matches up to 100 at a time; "
                               "export the ones you want from iTunes/Apple Music individually instead.")
    if kind not in (None, "music", "video"):
        kind = None

    def run(job):
        out = []
        for i, (name, entries) in enumerate(sources):
            res = importer.match_entries(uid, entries, kind, alias,
                                         lambda d, t, m, i=i: job.progress(d, t, f"{m} ({i + 1} of {len(sources)})"))
            out.append({"name": name, **res})
        return {"sources": out}
    return jsonify(job=jobs.submit("import", f"Matching {len(sources)} list(s)", run))


@bp.get("/api/import/shows")
def api_import_shows():
    return jsonify(shows=importer.show_names(current_user()))


@bp.get("/api/servers")
def api_servers():
    if not g.account["is_admin"]:
        abort(403)
    return jsonify(servers=[{"machine_id": s["machine_id"], "name": s["name"]} for s in importer.other_servers()])


@bp.get("/api/servers/<machine_id>/playlists")
def api_server_playlists(machine_id: str):
    if not g.account["is_admin"]:
        abort(403)
    return jsonify(playlists=importer.remote_playlists(machine_id))


# --- export -------------------------------------------------------------------------------

@bp.get("/api/pl/<int:key>/export")
def api_export(key: int):
    fmt = request.args.get("format", "m3u8")
    style = request.args.get("paths", "plex")
    if fmt not in ("m3u8", "csv", "json") or style not in exporter.PATH_STYLES:
        abort(400, description="Unknown export format.")
    name, data, mime = exporter.export_one(current_user(), str(key), fmt, style,
                                           request.args.get("find", ""), request.args.get("replace", ""))
    return Response(data, mimetype=mime, headers=_attachment(name))


def _attachment(name: str) -> dict:
    from urllib.parse import quote
    ascii_name = name.encode("ascii", "ignore").decode() or "playlist"
    return {"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"}


@bp.post("/api/backup")
def api_backup():
    """Zip of every playlist (JSON + m3u8) for the current user, or for everyone (admin)."""
    everyone = bool(_body().get("everyone")) and g.account["is_admin"]
    uid = current_user()
    users = [(u["id"], u["title"]) for u in plex.list_users()] if everyone else [(uid, plex.user_title(uid))]
    exports = _exports_dir()

    def run(job):
        data = exporter.backup_zip(users, job.progress)
        # random part: a backup of everyone's playlists can't be fetched by guessing the time
        name = f"playlists-backup-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(8)}.zip"
        (exports / name).write_bytes(data)
        return {"file": name, "size": len(data)}
    return jsonify(job=jobs.submit("backup", "Backing up playlists", run))


@bp.get("/api/download/<name>")
def api_download(name: str):
    if not re.fullmatch(r"playlists-backup-\d{8}-\d{6}-[0-9a-f]{16}\.zip", name):
        abort(404)
    path = _exports_dir() / name
    if not path.exists():
        abort(404, description="That download has expired. Make a new backup.")
    return Response(path.read_bytes(), mimetype="application/zip", headers=_attachment(name))


def _exports_dir():
    from flask import current_app
    d = current_app.config["ENV_CONFIG"].config_dir / "exports"
    d.mkdir(exist_ok=True)
    for old in d.glob("*.zip"):  # keep the folder from growing forever
        if time.time() - old.stat().st_mtime > 86400:
            old.unlink(missing_ok=True)
    return d


@bp.get("/api/thumb")
def api_thumb():
    path = request.args.get("path", "")
    width = min(600, max(40, request.args.get("w", 120, type=int)))
    try:
        data, ctype = plexdata.thumb_bytes(current_user(), path, width)
    except Exception:
        abort(404)
    return Response(data, mimetype=ctype, headers={"Cache-Control": "private, max-age=86400"})


# --- automation: progress mode ---------------------------------------------------------

@bp.post("/api/pl/<int:key>/progress")
def api_progress(key: int):
    """{on: true|false} turns progress mode on or off (off puts everything back)."""
    uid, actor, on = current_user(), g.account["title"], bool(_body().get("on"))
    if on:
        run = lambda job: progress.enable(uid, str(key), actor)  # noqa: E731
    else:
        def run(job):
            progress.disable(uid, str(key), actor)
            return {"result": "off"}
    return jsonify(job=jobs.submit("progress", "Progress mode", run, lock_key=f"pl:{uid}:{key}"))


@bp.post("/api/pl/<int:key>/progress/reset")
def api_progress_reset(key: int):
    uid, actor = current_user(), g.account["title"]
    return jsonify(job=jobs.submit("progress", "Resetting progress",
                                   lambda job: progress.reset(uid, str(key), actor), lock_key=f"pl:{uid}:{key}"))


# --- automation page (admin) ------------------------------------------------------------

def _task_info() -> list[dict]:
    from . import TASKS, task_minutes
    return [{"id": tid, "label": label, "minutes": task_minutes(tid)} for tid, (_, _, label) in TASKS.items()]


@bp.get("/automation")
def automation_page():
    _require_admin()
    return render_template("playlists/automation.html")


@bp.get("/api/automation")
def api_automation():
    _require_admin()
    r = folders.root()
    return jsonify(
        folder=str(r) if r else (db.get_setting("playlists.folder") or ""), folder_ok=r is not None,
        folder_hint=folders.default_root_hint(),
        folder_style=db.get_setting("playlists.folder_style", "plex") or "plex",
        folder_find=db.get_setting("playlists.folder_find", "") or "",
        folder_replace=db.get_setting("playlists.folder_replace", "") or "",
        files=folders.list_files(), folder_links=folders.links(),
        progress=progress.all_rows(),
        health_users=db.get_setting("playlists.health_users", "all") or "all", health_last=health.last_run(),
        tasks=_task_info())


@bp.post("/api/automation/settings")
def api_automation_settings():
    _require_admin()
    from ...core import scheduler
    from . import TASKS
    body = _body()
    if "folder" in body:
        folders.set_root(str(body["folder"] or ""))
    if body.get("folder_style") in exporter.PATH_STYLES:
        db.set_setting("playlists.folder_style", body["folder_style"])
    for k in ("folder_find", "folder_replace"):
        if k in body:
            db.set_setting(f"playlists.{k}", str(body[k] or "")[:500])
    if body.get("health_users") in ("all", "owner"):
        db.set_setting("playlists.health_users", body["health_users"])
    for tid, minutes in (body.get("tasks") or {}).items():
        if tid in TASKS:
            m = max(1, min(24 * 60, _num(minutes, int) or TASKS[tid][1]))
            db.set_setting(TASKS[tid][0], str(m))
            scheduler.reschedule(tid, m)
    db.log_activity("Changed automation settings", actor=g.account["title"])
    return jsonify(ok=True)


@bp.post("/api/automation/run/<task_id>")
def api_automation_run(task_id: str):
    _require_admin()
    from . import TASKS, task_fn
    if task_id not in TASKS:
        abort(404)
    if task_id == "playlists.health":
        fn = lambda job: health.run_all(job.progress)  # noqa: E731
    else:
        f = task_fn(task_id)
        fn = lambda job: f()  # noqa: E731
    return jsonify(job=jobs.submit("auto", TASKS[task_id][2], fn, lock_key=task_id))


@bp.post("/api/folder/link")
def api_folder_link():
    """{file, user} syncs a file into Plex; {key, user} writes a playlist out to the folder."""
    _require_admin()
    body, actor = _body(), g.account["title"]
    uid = current_user()
    if body.get("file"):
        name = str(body["file"])
        return jsonify(job=jobs.submit("folder", f"Syncing {name}", lambda job: folders.add_in(uid, name, actor)))
    key = str(_num(body.get("key"), int))
    return jsonify(job=jobs.submit("folder", "Writing playlist file", lambda job: folders.add_out(uid, key, actor)))


@bp.post("/api/folder/<int:link_id>/sync")
def api_folder_sync(link_id: int):
    _require_admin()
    row = db.query_one("SELECT * FROM folder_links WHERE id=?", (link_id,))
    if not row:
        abort(404)
    return jsonify(job=jobs.submit("folder", f"Syncing {row['file']}", lambda job: folders.run_one(dict(row), force=True)))


@bp.post("/api/folder/<int:link_id>/remove")
def api_folder_remove(link_id: int):
    _require_admin()
    folders.remove(link_id, g.account["title"])
    return jsonify(ok=True)


def arr_hook(payload: dict) -> dict:
    """Sonarr/Radarr/Lidarr 'On Import/Upgrade' webhook: check playlists a few minutes later, once
    Plex has scanned the new file. A burst of imports becomes a single check."""
    event = str(payload.get("eventType") or "")
    if event == "Test":
        return {"ok": True, "message": "StaticFree received the test."}
    from ...core import scheduler
    scheduled = scheduler.run_soon("playlists.health", 180)
    return {"ok": True, "scheduled": scheduled}


# --- smart playlists from rules ------------------------------------------------------------

@bp.get("/smart")
def smart_page():
    key = request.args.get("key") or ""
    # the page builds API paths from it: a playlist key or nothing
    key = key if key.isascii() and key.isdecimal() else ""
    return render_template("playlists/smart.html", user=current_user(), key=key,
                           is_admin=bool(g.account["is_admin"]))


@bp.get("/api/smart/catalog")
def api_smart_catalog():
    uid = current_user()
    secs = plexdata.sections(uid)
    by_kind = {"music": [s for s in secs if s["kind"] == "music"], "movie": [s for s in secs if s["kind"] == "movie"],
               "episode": [s for s in secs if s["kind"] == "show"]}
    return jsonify(**smart.catalog(), sections=by_kind)


@bp.get("/api/smart/choices")
def api_smart_choices():
    a = request.args
    return jsonify(choices=smart.choices(current_user(), a.get("section", ""), a.get("kind", ""), a.get("field", "")))


@bp.post("/api/smart/preview")
def api_smart_preview():
    return jsonify(smart.preview(current_user(), _body().get("spec") or {}))


@bp.post("/api/smart/create")
def api_smart_create():
    uid, body, actor = current_user(), _body(), g.account["title"]
    spec, live, title = body.get("spec") or {}, bool(body.get("live", True)), str(body.get("title") or "")[:200]
    return jsonify(job=jobs.submit("create", f"Creating \"{title}\"", lambda job: smart.create(uid, title, spec, live, actor)))


@bp.post("/api/smart/<int:key>/update")
def api_smart_update(key: int):
    uid, body, actor = current_user(), _body(), g.account["title"]
    return jsonify(job=jobs.submit("sync", "Updating rules", lambda job: smart.update(uid, str(key), body.get("spec") or {}, actor),
                                   lock_key=f"pl:{uid}:{key}"))


# --- keep sorted, suggestions, add to another playlist ------------------------------------

@bp.get("/api/autosort/modes")
def api_autosort_modes():
    return jsonify(modes=[{"id": k, "label": v} for k, v in autosort.MODES.items()])


@bp.post("/api/pl/<int:key>/autosort")
def api_autosort(key: int):
    uid, mode, actor = current_user(), _body().get("mode") or None, g.account["title"]
    def run(job):
        result = autosort.set_mode(uid, str(key), mode, actor)
        return {"status": autosort.status(uid, str(key)), "run": result}
    return jsonify(job=jobs.submit("sync", "Keeping it sorted", run, lock_key=f"pl:{uid}:{key}"))


@bp.get("/api/pl/<int:key>/suggest")
def api_suggest(key: int):
    return jsonify(suggest.for_playlist(current_user(), str(key)))


@bp.post("/api/pl/<int:key>/append")
def api_append(key: int):
    """Add items to the end of another playlist (Add to playlist / Move to playlist)."""
    uid, body, actor = current_user(), _body(), g.account["title"]
    keys = _keys(body.get("keys"))

    def run(job):
        current = [it["key"] for it in plexdata.playlist_items(uid, str(key))]
        have = set(current)
        new = [k for k in dict.fromkeys(keys) if k not in have]
        if new:
            edit.sync_to(uid, str(key), current + new, "Before adding items", progress=job.progress, actor=actor)
        return {"added": len(new), "already": len(keys) - len(new)}
    return jsonify(job=jobs.submit("sync", "Adding to playlist", run, lock_key=f"pl:{uid}:{key}"))


# --- folders (organizing inside StaticFree; Plex apps don't have playlist folders) ------

def _folder(uid: str, folder_id: int):
    row = db.query_one("SELECT * FROM folders WHERE id=? AND user=?", (int(folder_id), uid))
    if not row:
        abort(404, description="That folder doesn't exist.")
    return row


@bp.get("/api/folders")
def api_folders():
    uid = current_user()
    folders_ = [dict(r) for r in db.query("SELECT id, name FROM folders WHERE user=? ORDER BY name COLLATE NOCASE", (uid,))]
    return jsonify(folders=folders_)


@bp.post("/api/folders")
def api_folder_create():
    uid, name = current_user(), str(_body().get("name") or "").strip()[:80]
    if not name:
        abort(400, description="Give the folder a name.")
    if db.query_one("SELECT 1 FROM folders WHERE user=? AND name=?", (uid, name)):
        abort(400, description="There's already a folder with that name.")
    fid = db.execute("INSERT INTO folders(user, name) VALUES(?,?)", (uid, name))
    return jsonify(id=fid, name=name)


@bp.post("/api/folders/<int:folder_id>/rename")
def api_folder_rename(folder_id: int):
    uid, name = current_user(), str(_body().get("name") or "").strip()[:80]
    _folder(uid, folder_id)
    if not name:
        abort(400, description="Give the folder a name.")
    if db.query_one("SELECT 1 FROM folders WHERE user=? AND name=? AND id!=?", (uid, name, folder_id)):
        abort(400, description="There's already a folder with that name.")
    db.execute("UPDATE folders SET name=? WHERE id=?", (name, folder_id))
    return jsonify(ok=True)


@bp.post("/api/folders/<int:folder_id>/delete")
def api_folder_delete(folder_id: int):
    """Removes the folder only; its playlists stay and just aren't in a folder any more."""
    uid = current_user()
    _folder(uid, folder_id)
    db.execute("DELETE FROM folder_items WHERE folder_id=?", (folder_id,))
    db.execute("DELETE FROM folders WHERE id=?", (folder_id,))
    return jsonify(ok=True)


@bp.post("/api/folders/assign")
def api_folder_assign():
    """{keys: [...], folder: id | null} puts playlists in a folder (or takes them out)."""
    uid, body = current_user(), _body()
    keys = [str(k) for k in (body.get("keys") or []) if str(k).isdigit()][:1000]
    fid = body.get("folder")
    if fid not in (None, ""):
        _folder(uid, int(fid))
    for k in keys:
        if fid in (None, ""):
            db.execute("DELETE FROM folder_items WHERE user=? AND pl_key=?", (uid, k))
        else:
            db.execute("INSERT INTO folder_items(user, pl_key, folder_id) VALUES(?,?,?) "
                       "ON CONFLICT(user, pl_key) DO UPDATE SET folder_id=excluded.folder_id", (uid, k, int(fid)))
    return jsonify(ok=True, count=len(keys))
