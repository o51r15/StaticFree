"""Fixes for the code scanning alerts: each test names the problem it keeps fixed."""
import hashlib
import os
import sys
import threading
import time

import pytest

from staticfree import db
from staticfree.core import plex, report
from staticfree.core import routes as core_routes
from staticfree.core.routes import _safe_next
from staticfree.tools.playlists.services import formats, housekeeping


def _signed_in(app, admin: bool):
    db.execute("INSERT INTO accounts(id, username, title, is_admin, allowed) VALUES(?,?,?,?,1)",
               (7 if admin else 8, "u", "User", 1 if admin else 0))
    c = app.test_client()
    with c.session_transaction() as s:
        s["account_id"], s["csrf"] = (7 if admin else 8), "t"
    return c


# --- watch-order lines: same results, and long lines stay fast -----------------------------

@pytest.mark.parametrize("line, want", [
    ("Star Trek DS9 S05E08", ("episode", "Star Trek DS9", 5, 8)),
    ("Arrow - s01e01", ("episode", "Arrow", 1, 1)),
    ("Arrow.S01E01.720p", ("episode", "Arrow", 1, 1)),
    ("The Flash 2x05", ("episode", "The Flash", 2, 5)),
    ("DS9 5 8", ("episode", "DS9", 5, 8)),
    ("Babylon 5 1 2", ("episode", "Babylon 5", 1, 2)),
    ("Iron Man (2008)", ("movie", "Iron Man", None, None)),
    ("Dune [2021]", ("movie", "Dune", None, None)),
    ("Heat", ("movie", "Heat", None, None)),
])
def test_watchorder_lines(line, want):
    e = formats.parse_watchorder(line)[0]
    got = (e.kind, e.show if e.kind == "episode" else e.title, e.season, e.episode)
    assert got == want
    if line.startswith("Iron Man"):
        assert e.year == 2008


def test_watchorder_long_lines_are_fast():
    """CodeQL: polynomial regular expressions on uncontrolled data (alerts 5-8)."""
    t0 = time.time()
    for bad in ("a" + " " * 20000 + "!", "a" + "-" * 20000 + "x", "a" + " 1" * 10000 + "x", "a" + " (" * 10000):
        formats.parse_watchorder(bad)
    assert time.time() - t0 < 1


# --- CSV: formulas become text, and come back unchanged ------------------------------------

def test_csv_formulas_are_text_and_round_trip():
    """AI scan: formula elements in a CSV file (alert 14)."""
    items = [{"type": "track", "title": '=HYPERLINK("http://x","y")', "artist": "-Artist", "album": "@x"},
             {"type": "track", "title": "Plain", "artist": "Band"}]
    text = formats.to_csv(items)
    assert "'=HYPERLINK" in text and ",'-Artist," in text and "'@x" in text
    assert ",Plain,Band," in text
    back = formats.parse_watchorder(text)
    assert (back[0].title, back[0].artist) == ('=HYPERLINK("http://x","y")', "-Artist")
    assert (back[1].title, back[1].artist) == ("Plain", "Band")


def test_duplicate_check_titles_are_capped():
    """AI scan: inefficient regular expression in the duplicate check (alert 11)."""
    t0 = time.time()
    housekeeping.norm("(" * 200000)
    housekeeping.norm("x - " * 50000)
    assert time.time() - t0 < 1
    assert housekeeping.norm("Song (Remastered 2011)") == housekeeping.norm("Song")


# --- sign-in --------------------------------------------------------------------------------

def test_next_refuses_tabs_and_newlines(app):
    """AI scan: open redirect through /<tab>/ (alert 13)."""
    with app.test_request_context():
        for bad in ("/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "/ /evil.example", "/\x00x"):
            assert _safe_next(bad) == "/", repr(bad)
        assert _safe_next("/playlists/?user=owner") == "/playlists/?user=owner"


def test_post_without_a_session_token_is_refused(app):
    """AI scan: CSRF guard compared against '-' when the session had no token (alert 16)."""
    c = app.test_client()                                   # never shown a page: no token in the session
    for sent in ("-", ""):
        r = c.post("/auth/manual", data={"token": "x", "csrf_token": sent})
        assert r.status_code == 400 and "session expired" in r.get_data(as_text=True), sent


def test_pin_tries_are_counted_before_plex_answers(app, monkeypatch):
    """AI scan: PIN tries sent at the same moment all saw the same count (alert 18)."""
    db.set_setting("server", {"url": "http://127.0.0.1:1", "token": "x", "machine_id": "m"})
    db.execute("INSERT INTO accounts(id, username, title, allowed) VALUES(11,'k','Kid',1)")
    monkeypatch.setattr(plex, "list_users", lambda force=False: [
        {"id": "11", "title": "Kid", "thumb": "", "kind": "home", "protected": True}])
    gate, asked = threading.Event(), []

    def slow_check(uid, pin):
        asked.append(pin)
        gate.wait(5)
        return False
    monkeypatch.setattr(plex, "check_home_pin", slow_check)
    core_routes._pin_fails.clear()
    codes = []

    def guess(i):
        c = app.test_client()
        with c.session_transaction() as s:
            s["csrf"] = "t"
        codes.append(c.post("/auth/home", json={"id": "11", "pin": f"{i:04d}"},
                            headers={"X-CSRF-Token": "t"}).status_code)
    threads = [threading.Thread(target=guess, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    gate.set()
    for t in threads:
        t.join(10)
    assert len(asked) == 5                                  # only five ever reached Plex
    assert sorted(codes) == [403] * 5 + [429] * 7


def test_setup_error_names_no_exception(app, monkeypatch):
    """CodeQL: information exposure through an exception (alert 3)."""
    c = _signed_in(app, admin=True)
    db.execute("UPDATE accounts SET token='tok' WHERE id=7")

    def boom(url, token):
        raise RuntimeError("secret internals at /opt/x")
    monkeypatch.setattr(plex, "try_connect", boom)
    r = c.post("/setup", json={"url": "http://10.0.0.9:32400"}, headers={"X-CSRF-Token": "t"})
    assert r.status_code == 400 and "internals" not in r.get_data(as_text=True)


# --- playlists ------------------------------------------------------------------------------

def test_smart_page_key_must_be_a_number(app):
    """AI scan: a crafted key made the page's own requests go to other endpoints (alert 15)."""
    db.set_setting("server", {"url": "http://127.0.0.1:1", "token": "x", "machine_id": "m"})
    c = _signed_in(app, admin=True)
    page = c.get("/playlists/smart?key=../../../api/hooks/secret%3F").get_data(as_text=True)
    assert "hooks/secret" not in page
    assert "4242" in c.get("/playlists/smart?key=4242").get_data(as_text=True)


def test_import_from_another_server_is_admin_only(app, monkeypatch):
    """AI scan: missing authorization on import-match with a server (alert 9)."""
    db.set_setting("server", {"url": "http://127.0.0.1:1", "token": "x", "machine_id": "m"})
    from staticfree.tools.playlists.services import importer
    called = []
    monkeypatch.setattr(importer, "remote_entries", lambda s, p: called.append(1) or ("x", []))
    c = _signed_in(app, admin=False)
    r = c.post("/playlists/api/import/match", json={"server": "abc", "playlist": "1"}, headers={"X-CSRF-Token": "t"})
    assert r.status_code == 403 and not called


# --- problem reports ------------------------------------------------------------------------

def test_report_sends_the_description_as_previewed(tmp_path, tmp_db, monkeypatch):
    """AI scan: the raw description was sent though the preview was cleaned (alert 12)."""
    db.set_setting("server", {"url": "http://10.0.0.5:32400", "token": "ServerTokenQwerty98765", "machine_id": "m"})
    monkeypatch.setattr(report, "_plex", lambda: {"state": "ok"})
    monkeypatch.setattr(report, "_people", lambda: [])
    monkeypatch.setattr(report, "_libraries", lambda: [])

    class Env:
        config_dir = tmp_path
        log_dir = tmp_path
    shown: dict = {}
    what = r"It broke with token ServerTokenQwerty98765 on D:\Media\Secret Stuff\list.m3u8"
    _, summary = report.build(Env, what, "", hide=True, out=shown)
    assert "ServerTokenQwerty98765" not in shown["what"] and "Secret Stuff" not in shown["what"]
    assert shown["what"] in summary
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"report_id": "R-1", "stored": True, "sha256": hashlib.sha256(b"z").hexdigest()}

    class Http:
        def post(self, url, **kw):
            sent.update(kw["data"])
            return Resp()
    report.send(b"z", summary, what, http=Http())                # even the raw text is cleaned on the way out
    assert "ServerTokenQwerty98765" not in sent["what"] + sent["title"]


# --- storage --------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_database_is_owner_only(tmp_path):
    """AI scan: database world-readable (alert 17)."""
    p = tmp_path / "x.db"
    old = os.umask(0o022)
    try:
        db.init_db(p)
        db.execute("CREATE TABLE IF NOT EXISTS t(x)")
    finally:
        os.umask(old)
    for f in (p, p.with_name("x.db-wal"), p.with_name("x.db-shm")):
        if f.exists():
            assert f.stat().st_mode & 0o077 == 0, f
