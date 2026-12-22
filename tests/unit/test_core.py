from staticfree import db
from staticfree.core.routes import _safe_next


def test_migrations_and_settings(tmp_db):
    assert db.query_one("PRAGMA user_version")[0] == len(db.MIGRATIONS)
    db.set_setting("x", {"a": 1})
    assert db.get_setting("x") == {"a": 1}
    db.set_setting("x", [2])
    assert db.get_setting("x") == [2]
    assert db.get_setting("missing", "d") == "d"


def test_migrations_idempotent(tmp_db):
    db.init_db(tmp_db)
    assert db.query_one("PRAGMA user_version")[0] == len(db.MIGRATIONS)


def test_safe_next(app):
    with app.test_request_context():
        assert _safe_next("/playlists/") == "/playlists/"
        assert _safe_next("//evil.com") == "/"
        assert _safe_next("https://evil.com") == "/"
        assert _safe_next("/\\evil.com") == "/"
        assert _safe_next(None) == "/"


def test_requires_login(app):
    c = app.test_client()
    r = c.get("/playlists/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/health").status_code == 200
    assert c.get("/api/users").status_code == 401


def test_csrf_blocks_post(app):
    c = app.test_client()
    assert c.post("/auth/pin").status_code == 400
