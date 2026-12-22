"""Report a problem: one zip with a plain-words summary first, and what's needed to look into it.

Never in it: Plex tokens, the webhook key, the app's secret key, PINs. Settings are copied by name from a list of
safe ones; every text then has each secret StaticFree stores removed by value, followed by a sweep for anything
token-shaped. "Hide titles and file paths" swaps playlist titles and folder/file names for placeholders, keeping
the structure. Nothing is sent until the admin presses Send; the relay files it under a report ID and opens an
issue with the summary only.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import secrets
import shutil
import sys
import time
import zipfile
from pathlib import Path

from .. import APP_NAME, __version__, db

RELAY_URL = "https://report.sickbot.org/v1/report/staticfree"
SAFE_SETTINGS = ("playlists.sync_minutes", "playlists.folder_minutes", "playlists.progress_minutes",
                 "playlists.autosort_minutes", "playlists.health_minutes", "playlists.health_users",
                 "playlists.folder_style", "playlists.health_last")
ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # no 0/O, 1/I: easy to read out

_SECRETISH = re.compile(r"(token|secret|password|passwd|api_?key|pin|cookie|session|csrf)", re.I)
_LONG_B64 = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")
# token=..., "password": "...", X-Plex-Token=... in URLs and JSON. Not bare "key": playlist and item keys are
# fine, and the webhook key is removed by value.
_KV = re.compile(r'(?i)((?:x-plex-token|api_?key|access_?token|auth_?token|token|password|secret|pin)'
                 r'\\?"?\s*[:=]\s*\\?"?)[^"\\&\s,}]{4,}')


class ReportError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.user_message = message


def install_id() -> str:
    """A random ID for this install, made once. Links reports from the same install; says nothing about anyone."""
    iid = db.get_setting("install_id")
    if not iid:
        iid = "I-" + "".join(secrets.choice(ID_ALPHABET) for _ in range(6))
        db.set_setting("install_id", iid)
    return iid


# --- keeping secrets out ------------------------------------------------------------

def known_secrets() -> list[str]:
    """Every secret StaticFree holds, by value: the owner's Plex token, the server token, the webhook key, the
    session secret, the Plex client id, and the server tokens of other users still in memory."""
    found: set[str] = set()
    server = db.get_setting("server") or {}
    for v in (server.get("token"), db.get_setting("hooks.secret"), db.get_setting("secret_key"),
              db.get_setting("client_id")):
        if isinstance(v, str) and v:
            found.add(v)
    try:
        for r in db.query("SELECT token FROM accounts WHERE token IS NOT NULL AND token <> ''"):
            found.add(r["token"])
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import plex
        with plex._lock:
            for _, srv in plex._servers.values():
                tok = getattr(srv, "_token", None)
                if tok:
                    found.add(tok)
    except Exception:  # noqa: BLE001
        pass
    return sorted((x for x in found if len(x) >= 4), key=len, reverse=True)


def clean(text: str, secret_values: list[str]) -> str:
    for s in secret_values:
        if s in text:
            text = text.replace(s, "***")
    text = _KV.sub(r"\1***", text)
    return _LONG_B64.sub("***", text)


def strip(obj):
    """Drop any field whose name sounds secret, at any depth."""
    if isinstance(obj, dict):
        return {k: ("***" if _SECRETISH.search(str(k)) else strip(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [strip(v) for v in obj]
    return obj


class Hider:
    """Consistent placeholders for playlist titles and path parts, so the structure survives without the names."""

    # a path runs to the end of the line or a quote: folder names have spaces, so anything after a path on the
    # same line is hidden with it (the safe side)
    _PATH = re.compile(r"[A-Za-z]:\\[^\n\r\"'<>|*?]+|(?<![\w.:/])/(?:[^/\n\r\"'<>|*?]+/)+[^/\n\r\"'<>|*?]*")
    _QUOTED = re.compile(r"(['\"])([^'\"\n]{2,120})\1")

    def __init__(self):
        self.names: dict[str, str] = {}

    def name(self, s: str, kind: str) -> str:
        if s not in self.names:
            self.names[s] = f"{kind}-{len(self.names) + 1}"
        return self.names[s]

    def path(self, p: str) -> str:
        sep = "\\" if "\\" in p else "/"
        out = []
        bits = p.split(sep)
        for i, b in enumerate(bits):
            if not b or (i == 0 and b.endswith(":")):
                out.append(b)
            elif i == len(bits) - 1 and "." in b:
                stem, ext = b.rsplit(".", 1)
                out.append(self.name(stem, "file") + "." + ext)
            else:
                out.append(self.name(b, "folder"))
        return sep.join(out)

    def text(self, s: str) -> str:
        s = self._PATH.sub(lambda m: self.path(m.group(0)) if len(m.group(0)) > 3 else m.group(0), s)
        return self._QUOTED.sub(lambda m: m.group(1) + self.name(m.group(2), "title") + m.group(1), s)

    def deep(self, obj, key: str = ""):
        if isinstance(obj, dict):
            return {k: self.deep(v, k) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.deep(v, key) for v in obj]
        if not isinstance(obj, str) or not obj:
            return obj
        if key in ("title", "looked_for"):
            return self.name(obj, "title")
        if "path" in key or key.endswith(("file", "folder")):     # also settings such as playlists.folder
            return self.path(obj)
        if key in ("message", "reason", "spec", "log"):
            return self.text(obj)
        return obj


# --- gathering ----------------------------------------------------------------------

def _q(sql: str, args: tuple = ()) -> list[dict]:
    try:
        return [dict(r) for r in db.query(sql, args)]
    except Exception:  # noqa: BLE001 - a table missing on an old install mustn't stop the report
        return []


def _count(sql: str) -> int:
    try:
        return int(db.query_one(sql)["n"])
    except Exception:  # noqa: BLE001
        return 0


def _install_kind() -> str:
    if os.environ.get("STATICFREE_DOCKER") or Path("/.dockerenv").exists():
        return "docker"
    if getattr(sys, "frozen", False):
        return "windows exe"
    return "source"


def _plex() -> dict:
    """Is the server answering, which version, and how long it took (no address or token)."""
    from . import plex
    if not plex.is_configured():
        return {"state": "not set up"}
    try:
        t0 = time.time()
        root = plex.user_server(plex.OWNER).query("/").attrib
        return {"state": "ok", "version": root.get("version"), "platform": root.get("platform"),
                "answered_in_ms": int((time.time() - t0) * 1000), "secure": plex.server_config().url.startswith("https")}
    except Exception as e:  # noqa: BLE001
        return {"state": "not reachable", "detail": f"{type(e).__name__}: {e}"}


def _playlist_trace(name: str) -> dict:
    """Everything StaticFree knows about the playlist the admin named: the owner's live copy in Plex, its saved
    versions (counts, not items), copies, folder links, progress mode, keep sorted and smart rules."""
    q = f"%{name.strip()}%"
    out: dict = {"looked_for": name}
    live = []
    try:
        from ..tools.playlists.services import plexdata
        for p in plexdata.list_playlists("owner"):
            if name.strip().lower() in (p.get("title") or "").lower():
                live.append({k: p.get(k) for k in ("key", "title", "type", "smart", "count", "duration", "updated")})
    except Exception as e:  # noqa: BLE001
        live = [{"error": f"{type(e).__name__}: {e}"}]
    out["in_plex_now"] = live
    keys = {str(p["key"]) for p in live if p.get("key")}
    out["saved_versions"] = _q("SELECT id, playlist_key, plex_user, title, reason, created_at, "
                               "json_array_length(items) items FROM snapshots WHERE title LIKE ? "
                               "ORDER BY created_at DESC LIMIT 40", (q,))
    keys |= {r["playlist_key"] for r in out["saved_versions"]}
    out["copies"] = _q("SELECT id, src_user, src_key, dst_user, dst_key, title, status, message, last_synced "
                       "FROM links WHERE title LIKE ?", (q,))
    out["progress_mode"] = _q("SELECT user, pl_key, title, json_array_length(master) total, "
                              "json_array_length(hidden) hidden, message, last_run FROM progress WHERE title LIKE ?", (q,))
    if keys:
        marks = ",".join("?" * len(keys))
        args = tuple(keys)
        out["keep_sorted"] = _q(f"SELECT user, pl_key, mode, message, last_run FROM autosort WHERE pl_key IN ({marks})", args)  # noqa: S608
        out["smart_rules"] = _q(f"SELECT user, pl_key, spec, live, updated FROM smart_rules WHERE pl_key IN ({marks})", args)  # noqa: S608
        out["folder_links"] = _q(f"SELECT user, file, direction, pl_key, status, message, last_run FROM folder_links "  # noqa: S608
                                 f"WHERE pl_key IN ({marks})", args)
        out["repair_baseline"] = _q(f"SELECT user, pl_key, json_array_length(items) items, updated FROM baselines "  # noqa: S608
                                    f"WHERE pl_key IN ({marks})", args)
    return out


def build(env, what: str, when: str, hide: bool, playlist: str = "") -> tuple[bytes, str]:
    """(zip bytes, plain summary). env is the app's EnvConfig (for the log folder and data folder)."""
    hider = Hider() if hide else None
    secret_values = known_secrets()
    plex_state = _plex()
    db_path = Path(db._db_path) if db._db_path else None
    environment = {
        "staticfree": __version__, "install": _install_kind(), "python": platform.python_version(),
        "os": platform.platform(), "time_zone": time.strftime("%Z %z"),
        "schema": (db.query_one("PRAGMA user_version") or [None])[0],
        "db_mb": round(db_path.stat().st_size / 1048576, 1) if db_path and db_path.exists() else None,
        "free_gb": round(shutil.disk_usage(str(env.config_dir)).free / 1e9, 1),
    }
    counts = {
        "people_allowed": _count("SELECT COUNT(*) n FROM accounts WHERE allowed=1 AND is_admin=0"),
        "copies": {r["status"]: r["n"] for r in _q("SELECT status, COUNT(*) n FROM links GROUP BY status")},
        "folder_links": {r["status"]: r["n"] for r in _q("SELECT status, COUNT(*) n FROM folder_links GROUP BY status")},
        "progress_mode": _count("SELECT COUNT(*) n FROM progress"),
        "keep_sorted": _count("SELECT COUNT(*) n FROM autosort"),
        "smart_rules": _count("SELECT COUNT(*) n FROM smart_rules"),
        "folders": _count("SELECT COUNT(*) n FROM folders"),
        "saved_versions": _count("SELECT COUNT(*) n FROM snapshots"),
        "repair_baselines": _count("SELECT COUNT(*) n FROM baselines"),
    }
    problems = {
        "copies": _q("SELECT title, message, last_synced FROM links WHERE status='error' LIMIT 20"),
        "folder_links": _q("SELECT file, message, last_run FROM folder_links WHERE status='error' LIMIT 20"),
        "progress_mode": _q("SELECT title, message, last_run FROM progress WHERE message IS NOT NULL LIMIT 20"),
        "keep_sorted": _q("SELECT pl_key, message, last_run FROM autosort WHERE message IS NOT NULL LIMIT 20"),
    }

    # the summary: plain words first, so whoever opens the report knows where to look
    since = time.time() - 2 * 86400

    def at(ts) -> str:
        return time.strftime("%b %d %H:%M", time.localtime(float(ts or 0)))

    lines = [f"Problem report - {APP_NAME} {__version__} - install {install_id()} - "
             f"{time.strftime('%Y-%m-%d %H:%M %Z')}", "",
             "What went wrong (in the person's words):", (what or "(not filled in)").strip(), "",
             f"Roughly when: {when.strip() or '(not said)'}",
             # the summary becomes a public issue: with "hide" on, the name the admin typed is hidden too
             "Playlist: " + ((hider.name(playlist.strip(), "title") if hider else playlist.strip())
                             if playlist.strip() else "(not named)"), "",
             "At a glance:"]
    if plex_state.get("state") == "ok":
        lines.append(f"- Plex Media Server: answering, version {plex_state.get('version')} on "
                     f"{plex_state.get('platform')}, {plex_state.get('answered_in_ms')} ms")
    else:
        lines.append(f"- Plex Media Server: {plex_state.get('state')}"
                     + (f" ({plex_state['detail']})" if plex_state.get("detail") else ""))
    lines.append(f"- {counts['people_allowed']} other people allowed; "
                 f"{sum(counts['copies'].values())} copies kept updated, {counts['progress_mode']} in progress mode, "
                 f"{counts['keep_sorted']} kept sorted, {sum(counts['folder_links'].values())} folder links")
    stuck = [(k, len(v)) for k, v in problems.items() if v]
    if stuck:
        lines.append("- Background jobs with a problem: " + ", ".join(f"{k.replace('_', ' ')} ({n})" for k, n in stuck))
    failed = _q("SELECT title, message, created_at FROM jobs WHERE status='failed' AND created_at >= ? "
                "ORDER BY created_at DESC LIMIT 3", (since,))
    if failed:
        lines.append("- Failed jobs in the last 2 days:")
        lines += [f"    {at(j['created_at'])}  {j['title']}: {j['message']}" for j in failed]
    errors = _q("SELECT message, ts FROM activity WHERE level='error' AND ts >= ? ORDER BY id DESC LIMIT 5", (since,))
    if errors:
        lines.append("- Errors in the last 2 days:")
        lines += [f"    {at(e['ts'])}  {e['message'][:200]}" for e in errors]
    if not failed and not errors:
        lines.append("- No errors or failed jobs in the last 2 days.")
    lines += ["", f"Computer: {environment['os']}, Python {environment['python']}, {environment['install']}, "
                  f"database {environment['db_mb']} MB, {environment['free_gb']} GB free.",
              "Playlist titles and file paths are " + ("hidden (placeholders)." if hide else "included.")]
    summary = clean("\n".join(lines), secret_values)
    if hider:
        summary = hider.text(summary)

    def j(obj) -> str:
        if hider:
            obj = hider.deep(obj)
        return clean(json.dumps(strip(obj), indent=1, default=str, ensure_ascii=False), secret_values)

    settings = {k: db.get_setting(k) for k in SAFE_SETTINGS}
    settings["playlists.folder"] = db.get_setting("playlists.folder") or ""
    files: dict[str, str] = {
        "SUMMARY.txt": summary,
        "environment.json": j(environment),
        "plex.json": j(plex_state),
        "settings.json": j(settings),
        "counts.json": j(counts),
        "problems.json": j(problems),
        "jobs.json": j(_q("SELECT id, kind, title, status, progress, total, message, created_at, finished_at "
                          "FROM jobs ORDER BY created_at DESC LIMIT 50")),
        "activity.json": j(_q("SELECT ts, level, actor, message FROM activity ORDER BY id DESC LIMIT 1000")),
    }
    if playlist.strip():
        files["playlist_trace.json"] = j(_playlist_trace(playlist))
    for p in sorted(Path(env.log_dir).glob("staticfree.log*"))[:3]:
        try:
            data = p.read_bytes()[-3_000_000:].decode("utf-8", "replace")
        except OSError:
            continue
        data = clean(data, secret_values)
        files[f"logs/{p.name}"] = hider.text(data) if hider else data

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in files:       # SUMMARY.txt first
            z.writestr(name, files[name])
    return buf.getvalue(), summary


# --- sending ------------------------------------------------------------------------

def send(data: bytes, summary: str, what: str, issue: bool = True, url: str | None = None, http=None) -> dict:
    """Send to the relay. Returns {report_id, issue_url, ...}; raises ReportError if it can't be sent intact.
    issue=False files the report privately without opening a public issue."""
    import requests
    http = http or requests
    digest = hashlib.sha256(data).hexdigest()
    title = (what or "Problem report").strip().splitlines()[0][:100] or "Problem report"
    try:
        r = http.post(url or os.environ.get("SF_REPORT_URL") or RELAY_URL, timeout=120,
                      data={"install_id": install_id(), "summary": summary, "title": title, "version": __version__,
                            "what": (what or "").strip()[:300], "sha256": digest, "issue": "1" if issue else "0"},
                      files={"file": ("report.zip", data, "application/zip")})
    except requests.RequestException as e:
        raise ReportError("Couldn't reach the report service. Download the report instead and attach it to an "
                          "issue on GitHub.") from e
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 300:
        raise ReportError(body.get("error") or f"The report service answered with an error ({r.status_code}).")
    # the relay stores the zip, reads it back and answers with its checksum: only a match counts as received
    if body.get("sha256") != digest or not body.get("stored"):
        raise ReportError("The report service didn't confirm it received the report intact. Try again, or "
                          "download the report instead.")
    sent = db.get_setting("reports_sent") or []
    sent.insert(0, {"report_id": body.get("report_id"), "issue_url": body.get("issue_url") or "",
                    "at": time.time(), "what": title})
    db.set_setting("reports_sent", sent[:50])
    db.log_activity(f"Problem report {body.get('report_id')} sent")
    return body
