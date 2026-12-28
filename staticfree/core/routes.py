"""Core pages: sign in, first-run setup, settings, health, jobs API."""
from __future__ import annotations

import logging
import secrets
import threading
import time

from flask import Blueprint, g, jsonify, redirect, render_template, request, session, url_for

from .. import __version__, db
from . import hooks, jobs, plex, plexauth

bp = Blueprint("core", __name__)
log = logging.getLogger("staticfree")


def _safe_next(target: str | None) -> str:
    """Only a path on this site. Browsers drop tabs and newlines from a URL, so "/\t/evil.example" would become
    "//evil.example": any control character, space or backslash is refused, as is "//"."""
    if (target and target.startswith("/") and not target.startswith("//")
            and not any(c <= " " or c in "\\\x7f" for c in target)):
        return target
    return url_for("core.index")


@bp.get("/")
def index():
    from ..tools import TOOLS
    return redirect(url_for(TOOLS[0].home_endpoint))


@bp.get("/health")
def health():
    return jsonify(status="ok", version=__version__)


# --- sign in -------------------------------------------------------------------

@bp.get("/login")
def login():
    has_admin = db.query_one("SELECT 1 FROM accounts WHERE is_admin=1") is not None
    return render_template("login.html", first_run=not has_admin, next=request.args.get("next", ""))


@bp.post("/auth/pin")
def pin_create():
    try:
        pin = plexauth.create_pin()
    except Exception:
        return jsonify(error="Could not reach plex.tv. Check this machine's internet connection."), 502
    session["pin_id"] = pin["id"]
    return jsonify(id=pin["id"], url=plexauth.auth_url(pin["code"]))


@bp.get("/auth/pin/<int:pin_id>")
def pin_check(pin_id: int):
    if session.get("pin_id") != pin_id:
        return jsonify(error="This sign-in attempt has expired. Try again."), 400
    try:
        token = plexauth.check_pin(pin_id)
    except plexauth.PinExpired:
        return jsonify(error="This sign-in attempt has expired. Try again."), 400
    except Exception:
        return jsonify(waiting=True)
    if not token:
        return jsonify(waiting=True)
    return _finish_login(token, request.args.get("next"))


@bp.post("/auth/manual")
def manual_login():
    """Advanced: sign in with a Plex token instead of the Plex sign-in page."""
    token = (request.form.get("token") or "").strip()
    if not token:
        return jsonify(error="Enter a Plex token."), 400
    return _finish_login(token, request.form.get("next"))


def _finish_login(token: str, next_url: str | None):
    try:
        info = plexauth.account_info(token)
    except Exception:
        return jsonify(error="Plex didn't accept that sign-in. Try again."), 400
    has_admin = db.query_one("SELECT id FROM accounts WHERE is_admin=1")
    existing = db.query_one("SELECT * FROM accounts WHERE id=?", (info["id"],))
    if not has_admin:
        db.execute("INSERT OR REPLACE INTO accounts(id, username, title, thumb, token, is_admin, allowed, last_login)"
                   " VALUES(?,?,?,?,?,1,1,?)",
                   (info["id"], info["username"], info["title"], info["thumb"], token, time.time()))
        db.log_activity(f"{info['title']} signed in and became the admin", actor=info["title"])
    elif existing and (existing["is_admin"] or existing["allowed"]):
        db.execute("UPDATE accounts SET title=?, thumb=?, last_login=?, token=CASE WHEN is_admin=1 THEN ? "
                   "ELSE NULL END WHERE id=?",
                   (info["title"], info["thumb"], time.time(), token, info["id"]))
    else:
        return jsonify(error=f"{info['title']} isn't allowed to use this StaticFree. "
                             "Ask the server owner to add you in Settings."), 403
    session.clear()          # fresh session (and CSRF token) for the signed-in user
    session["account_id"] = info["id"]
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True
    return jsonify(ok=True, next=_safe_next(next_url), csrf=session["csrf"])


# --- Plex Home profiles (managed accounts have no password, only a Home PIN) ----------

_pin_fails: dict[str, list[float]] = {}
_pin_lock = threading.Lock()
PIN_TRIES, PIN_WINDOW = 5, 300


def _home_profiles() -> list[dict]:
    """Home users the owner has allowed to use StaticFree."""
    if not plex.is_configured():
        return []
    allowed = {str(r["id"]) for r in db.query("SELECT id FROM accounts WHERE allowed=1 AND is_admin=0")}
    try:
        users = plex.list_users()
    except Exception:  # noqa: BLE001 - plex.tv unreachable: just show the normal sign-in
        return []
    return [{"id": u["id"], "title": u["title"], "thumb": u["thumb"], "protected": u.get("protected", False)}
            for u in users if u["kind"] == "home" and u["id"] in allowed]


@bp.get("/auth/home")
def home_profiles():
    return jsonify(profiles=_home_profiles())


@bp.post("/auth/home")
def home_login():
    data = request.get_json(silent=True) or {}
    uid, pin = str(data.get("id", "")), str(data.get("pin") or "").strip()
    prof = next((p for p in _home_profiles() if p["id"] == uid), None)
    if not prof:
        return jsonify(error="That profile can't use StaticFree. Ask the server owner to allow it in Settings."), 403
    if prof["protected"] and not pin:
        return jsonify(error="Enter the PIN for this profile.", need_pin=True), 400
    now = time.time()
    # Count the try before asking Plex, under a lock: tries sent at the same moment can't all see the same
    # count and get more than PIN_TRIES guesses. A right PIN takes its try off again.
    with _pin_lock:
        tries = [t for t in _pin_fails.get(uid, []) if now - t < PIN_WINDOW]
        if len(tries) >= PIN_TRIES:
            return jsonify(error="Too many wrong PINs. Wait a few minutes and try again."), 429
        _pin_fails[uid] = tries + [now]
    if not plex.check_home_pin(uid, pin):
        return jsonify(error="That PIN isn't right."), 403
    with _pin_lock:
        _pin_fails.pop(uid, None)
    db.execute("UPDATE accounts SET title=?, thumb=?, last_login=? WHERE id=?", (prof["title"], prof["thumb"], now, int(uid)))
    db.log_activity(f"{prof['title']} signed in (Plex Home profile)", actor=prof["title"])
    session.clear()
    session["account_id"] = int(uid)
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True
    return jsonify(ok=True, next=_safe_next(data.get("next")), csrf=session["csrf"])


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("core.login"))


# --- first run: pick a server ----------------------------------------------------

def _require_admin():
    if not g.account or not g.account["is_admin"]:
        from flask import abort
        abort(403, description="Only the server owner can change this.")


@bp.get("/setup")
def setup():
    _require_admin()
    return render_template("setup.html", current=db.get_setting("server"))


@bp.get("/setup/servers")
def setup_servers():
    _require_admin()
    try:
        servers = plexauth.owned_servers(g.account["token"])
    except Exception:
        return jsonify(error="Could not load your servers from plex.tv."), 502
    return jsonify(servers=[{k: s[k] for k in ("name", "machine_id", "version", "connections")} for s in servers])


@bp.post("/setup")
def setup_save():
    _require_admin()
    data = request.get_json(silent=True) or {}
    machine_id = data.get("machine_id")
    manual_url = (data.get("url") or "").strip()
    try:
        if manual_url:
            srv = plex.try_connect(manual_url, g.account["token"])
            cfg = {"url": manual_url.rstrip("/"), "token": g.account["token"],
                   "machine_id": srv.machineIdentifier, "name": srv.friendlyName}
        else:
            match = next((s for s in plexauth.owned_servers(g.account["token"]) if s["machine_id"] == machine_id), None)
            if not match:
                return jsonify(error="That server isn't on your Plex account."), 400
            url, srv = plex.pick_connection(match["connections"], match["token"])
            cfg = {"url": url, "token": match["token"], "machine_id": match["machine_id"], "name": match["name"]}
    except Exception:  # noqa: BLE001 - the reason goes to the log, not to the page
        log.warning("Couldn't connect to the Plex server", exc_info=True)
        return jsonify(error="Couldn't connect to that server. Check the address and that Plex is running; "
                             "the reason is in StaticFree's log."), 400
    db.set_setting("server", cfg)
    plex.reset_cache()
    db.log_activity(f"Server set to {cfg['name']} ({cfg['url']})", actor=g.account["title"])
    return jsonify(ok=True, name=cfg["name"], url=cfg["url"])


# --- settings & activity ---------------------------------------------------------

@bp.get("/settings")
def settings():
    _require_admin()
    allowed = db.query("SELECT id, title, username FROM accounts WHERE allowed=1 AND is_admin=0 ORDER BY title")
    return render_template("settings.html", server=db.get_setting("server"), allowed=[dict(r) for r in allowed])


@bp.post("/api/settings/access")
def settings_access():
    """Allow or remove a Plex user's access to this app."""
    _require_admin()
    data = request.get_json(silent=True) or {}
    uid, allow = str(data.get("id", "")), bool(data.get("allow"))
    if not uid.isdigit():
        return jsonify(error="Pick a user."), 400
    user = next((u for u in plex.list_users() if u["id"] == uid), None)
    if allow:
        if not user:
            return jsonify(error="That user doesn't have access to this server."), 400
        db.execute("INSERT INTO accounts(id, username, title, thumb, allowed) VALUES(?,?,?,?,1) "
                   "ON CONFLICT(id) DO UPDATE SET allowed=1", (int(uid), user["title"], user["title"], user["thumb"]))
    else:
        db.execute("UPDATE accounts SET allowed=0 WHERE id=? AND is_admin=0", (int(uid),))
    db.log_activity(f"{'Allowed' if allow else 'Removed'} app access for {user['title'] if user else uid}",
                    actor=g.account["title"])
    return jsonify(ok=True)


# --- help & problem reports -------------------------------------------------------

def _report_file():
    from flask import current_app
    d = current_app.config["ENV_CONFIG"].config_dir / "reports"
    d.mkdir(exist_ok=True)
    return d / "last-report.zip"


@bp.get("/help")
def help_page():
    _require_admin()     # a report holds server-wide details (everyone's activity)
    from . import report
    return render_template("help.html", install_id=report.install_id(), sent=db.get_setting("reports_sent") or [])


@bp.post("/api/report/build")
def report_build():
    """Put the problem report together (a few seconds: it checks the Plex server). Shown before it's sent."""
    _require_admin()
    from flask import current_app

    from . import report
    d = request.get_json(silent=True) or {}
    what, when = str(d.get("what") or "")[:4000], str(d.get("when") or "")[:200]
    playlist, hide = str(d.get("playlist") or "")[:200], bool(d.get("hide"))
    env, out = current_app.config["ENV_CONFIG"], _report_file()
    client = request.headers.get("User-Agent", "")      # read now: the job runs after the request is over

    def run(job):
        job.progress(0, message="Putting the report together")
        shown: dict = {}
        data, summary = report.build(env, what, when, hide, playlist, client, out=shown)
        out.write_bytes(data)
        # the description as the preview shows it: the raw text is never sent
        db.set_setting("report_draft", {"at": time.time(), "what": shown["what"], "summary": summary,
                                        "bytes": len(data)})
        return {"summary": summary, "bytes": len(data)}
    return jsonify(job=jobs.submit("report", "Put a problem report together", run, lock_key="report"))


@bp.get("/api/report/download")
def report_download():
    _require_admin()
    from flask import abort, send_file
    p = _report_file()
    if not p.is_file():
        abort(404)
    return send_file(p, as_attachment=True, download_name=f"staticfree-report-{time.strftime('%Y%m%d-%H%M')}.zip")


@bp.post("/api/report/send")
def report_send():
    _require_admin()
    from . import report
    draft = db.get_setting("report_draft") or {}
    p = _report_file()
    if not draft or not p.is_file() or time.time() - float(draft.get("at") or 0) > 3600:
        return jsonify(error="Put the report together first."), 400
    issue = bool((request.get_json(silent=True) or {}).get("issue", True))
    try:
        out = report.send(p.read_bytes(), draft["summary"], draft.get("what") or "", issue=issue)
    except report.ReportError as e:
        return jsonify(error=e.user_message), 502
    db.set_setting("report_draft", None)
    return jsonify(out)


@bp.get("/activity")
def activity():
    _require_admin()     # the log mentions everyone's playlists
    rows = db.query("SELECT * FROM activity ORDER BY ts DESC LIMIT 300")
    return render_template("activity.html", rows=[dict(r) for r in rows], jobs=jobs.recent(50))


# --- shared API -------------------------------------------------------------------

@bp.get("/api/users")
def api_users():
    _require_admin()     # the list of everyone on the server is the owner's business
    try:
        return jsonify(users=plex.list_users(force=request.args.get("refresh") == "1"))
    except Exception:
        return jsonify(error="Could not load users from plex.tv."), 502


@bp.get("/api/jobs/<job_id>")
def api_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return jsonify(error="Unknown job."), 404
    return jsonify(job)


@bp.get("/api/jobs")
def api_jobs():
    _require_admin()     # single jobs are fetched by their unguessable id
    return jsonify(jobs=jobs.recent())


# --- webhooks -------------------------------------------------------------------

@bp.post("/hooks/<name>")
def hook(name: str):
    """Public endpoint (no sign-in, no CSRF); the shared secret is the only key."""
    auth = request.authorization
    given = request.args.get("key") or request.headers.get("X-Api-Key") or (auth.password if auth else None)
    if not hooks.check(given):
        return jsonify(error="Wrong or missing key."), 401
    fn = hooks.get(name)
    if not fn:
        return jsonify(error="Unknown hook."), 404
    return jsonify(fn(request.get_json(silent=True) or {})), 202


@bp.get("/api/hooks/secret")
def hook_secret():
    _require_admin()
    return jsonify(secret=hooks.secret())


@bp.post("/api/hooks/secret")
def hook_secret_new():
    _require_admin()
    db.log_activity("Made a new webhook key", actor=g.account["title"])
    return jsonify(secret=hooks.new_secret())
