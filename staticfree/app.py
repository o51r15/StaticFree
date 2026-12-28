"""Flask app factory: core routes (sign-in, setup, settings), security, and the tool registry."""
from __future__ import annotations

import logging
import secrets
import sys
from logging.handlers import RotatingFileHandler

from flask import Flask, abort, g, jsonify, redirect, request, session, url_for

from . import APP_NAME, BRAND, __version__, db
from .config import EnvConfig, load_env_config
from .core import plex
from .tools import TOOLS

PUBLIC_ENDPOINTS = {"static", "core.login", "core.pin_create", "core.pin_check", "core.health",
                    "core.manual_login", "core.home_profiles", "core.home_login"}


def create_app(env: EnvConfig | None = None) -> Flask:
    env = env or load_env_config()
    _setup_logging(env)
    db.init_db(env.db_path)

    app = Flask(__name__)
    secret = db.get_setting("secret_key")
    if not secret:
        secret = secrets.token_hex(32)
        db.set_setting("secret_key", secret)
    app.config.update(
        SECRET_KEY=secret,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
        MAX_CONTENT_LENGTH=50 * 1024 * 1024,
        ENV_CONFIG=env,
    )

    from .core.routes import bp as core_bp
    app.register_blueprint(core_bp)
    for tool in TOOLS:
        app.register_blueprint(tool.blueprint, url_prefix=f"/{tool.slug}")
        if tool.start and not app.config.get("TESTING_NO_START"):
            tool.start()

    @app.before_request
    def _guard():
        g.account = None
        if request.endpoint == "static" or request.endpoint is None:
            return None
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.path.startswith("/hooks/"):
            # The token is put in the session when a page is shown. No token in the session means no page from
            # this site sent the request (a form on another site, say), so it's refused whatever was sent.
            sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
            expected = session.get("csrf") or ""
            if not expected or not secrets.compare_digest(sent, expected):
                abort(400, description="Your session expired. Reload the page and try again.")
        if request.endpoint in PUBLIC_ENDPOINTS or request.path.startswith("/hooks/"):
            return None
        acct_id = session.get("account_id")
        row = db.query_one("SELECT * FROM accounts WHERE id=? AND (is_admin=1 OR allowed=1)", (acct_id,)) \
            if acct_id else None
        if not row:
            session.clear()
            if request.path.startswith("/api/") or "/api/" in request.path:
                return jsonify(error="Please sign in again."), 401
            return redirect(url_for("core.login", next=request.full_path))
        g.account = row
        if not plex.is_configured() and request.endpoint not in ("core.setup", "core.setup_servers",
                                                                 "core.setup_save", "core.logout"):
            return redirect(url_for("core.setup"))
        return None

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    @app.context_processor
    def _inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return {"app_name": APP_NAME, "brand": BRAND, "version": __version__, "tools": TOOLS,
                "csrf_token": session["csrf"], "account": g.get("account")}

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(500)
    def _err(e):
        code = getattr(e, "code", 500)
        msg = getattr(e, "description", "Something went wrong.")
        if code == 500:
            logging.getLogger("staticfree").exception("unhandled error")
            msg = "Something went wrong. Details are in the log."
        if request.accept_mimetypes.best == "application/json" or "/api/" in request.path:
            return jsonify(error=msg), code
        from flask import render_template
        return render_template("error.html", code=code, message=msg), code

    return app


def _setup_logging(env: EnvConfig) -> None:
    log = logging.getLogger("staticfree")
    if log.handlers:
        return
    log.setLevel(env.log_level)
    fh = RotatingFileHandler(env.log_dir / "staticfree.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stderr:  # None in the windowed exe
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        log.addHandler(sh)
