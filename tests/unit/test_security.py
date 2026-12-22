from staticfree import db
from staticfree.core import hooks


def _signed_in(app, admin: bool):
    db.execute("INSERT INTO accounts(id, username, title, is_admin, allowed) VALUES(?,?,?,?,1)",
               (7 if admin else 8, "u", "User", 1 if admin else 0))
    c = app.test_client()
    with c.session_transaction() as s:
        s["account_id"] = 7 if admin else 8
        s["csrf"] = "t"
    return c


def test_security_headers(app):
    r = app.test_client().get("/login")
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_health_is_public_and_gives_only_status_and_version(app):
    from staticfree import __version__
    r = app.test_client().get("/health")
    assert r.status_code == 200 and r.get_json() == {"status": "ok", "version": __version__}


def test_webhook_needs_the_key(app):
    c = app.test_client()
    assert c.post("/hooks/arr", json={"eventType": "Test"}).status_code == 401
    key = hooks.secret()
    hooks.register("arr", lambda payload: {"ok": True})
    assert c.post("/hooks/arr?key=nope", json={}).status_code == 401
    assert c.post(f"/hooks/arr?key={key}", json={}).status_code == 202
    assert c.post("/hooks/arr", json={}, headers={"X-Api-Key": key}).status_code == 202
    assert c.post("/hooks/arr", json={}, auth=("sonarr", key)).status_code == 202


def test_non_admin_cannot_see_admin_things(app):
    db.set_setting("server", {"url": "http://127.0.0.1:1", "token": "x", "machine_id": "m"})
    c = _signed_in(app, admin=False)
    for url in ("/api/users", "/api/jobs", "/activity", "/settings", "/api/hooks/secret",
                "/playlists/api/automation", "/playlists/api/links", "/playlists/automation"):
        assert c.get(url).status_code == 403, url
    for url in ("/api/hooks/secret", "/playlists/api/links/sync-all", "/playlists/api/automation/settings",
                "/playlists/api/folder/link", "/playlists/api/pl/1/share"):
        assert c.post(url, json={}, headers={"X-CSRF-Token": "t"}).status_code == 403, url


def test_backup_download_names_are_strict(app):
    c = _signed_in(app, admin=True)
    for name in ("..%2Fstaticfree.db", "playlists-backup-20260101-000000.zip", "x.zip"):
        assert c.get(f"/playlists/api/download/{name}").status_code in (302, 404)
