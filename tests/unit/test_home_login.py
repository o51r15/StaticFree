"""Plex Home profile sign-in (managed accounts have no password, only a Home PIN checked by plex.tv)."""
import pytest

from staticfree import db
from staticfree.core import plex
from staticfree.core import routes as core_routes

PROFILES = [
    {"id": "owner", "title": "Me", "thumb": "", "kind": "owner"},
    {"id": "11", "title": "Kid", "thumb": "", "kind": "home", "protected": True},
    {"id": "12", "title": "Grandma", "thumb": "", "kind": "home", "protected": False},
    {"id": "13", "title": "Pal", "thumb": "", "kind": "friend", "protected": False},
    {"id": "14", "title": "NotAllowed", "thumb": "", "kind": "home", "protected": False},
]


@pytest.fixture()
def client(app, monkeypatch):
    db.set_setting("server", {"url": "http://127.0.0.1:1", "token": "x", "machine_id": "m"})
    for uid in (11, 12, 13):
        db.execute("INSERT INTO accounts(id, username, title, allowed) VALUES(?,?,?,1)", (uid, str(uid), str(uid)))
    monkeypatch.setattr(plex, "list_users", lambda force=False: PROFILES)
    monkeypatch.setattr(plex, "check_home_pin", lambda uid, pin: (uid, pin) in {("11", "1234"), ("12", "")})
    core_routes._pin_fails.clear()
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.h = {"X-CSRF-Token": "t"}
    return c


def test_profiles_list_only_allowed_home_users(client):
    ids = [p["id"] for p in client.get("/auth/home").get_json()["profiles"]]
    assert ids == ["11", "12"]       # not the owner, not the Friend, not the one never allowed


def test_profile_without_pin_signs_in_as_that_user(client):
    r = client.post("/auth/home", json={"id": "12"}, headers=client.h)
    assert r.status_code == 200
    with client.session_transaction() as s:
        assert s["account_id"] == 12 and s["csrf"] == r.get_json()["csrf"]
    # a non-admin: no settings
    assert client.get("/settings").status_code == 403


def test_pin_required_and_checked(client):
    assert client.post("/auth/home", json={"id": "11"}, headers=client.h).get_json()["need_pin"]
    assert client.post("/auth/home", json={"id": "11", "pin": "0000"}, headers=client.h).status_code == 403
    assert client.post("/auth/home", json={"id": "11", "pin": "1234"}, headers=client.h).status_code == 200


def test_wrong_pins_lock_out(client):
    for _ in range(5):
        assert client.post("/auth/home", json={"id": "11", "pin": "9999"}, headers=client.h).status_code == 403
    assert client.post("/auth/home", json={"id": "11", "pin": "1234"}, headers=client.h).status_code == 429


def test_not_allowed_and_csrf(client):
    assert client.post("/auth/home", json={"id": "14"}, headers=client.h).status_code == 403
    assert client.post("/auth/home", json={"id": "13"}, headers=client.h).status_code == 403   # Friends use Plex sign-in
    assert client.post("/auth/home", json={"id": "12"}).status_code == 400                       # no CSRF token
