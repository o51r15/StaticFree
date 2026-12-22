"""Problem reports: no secret ever reaches the zip or the summary, titles and paths can be hidden, only admins can
build one, and a report only counts as sent when the relay confirms the checksum."""
import hashlib
import io
import json
import zipfile

import pytest

from staticfree import db
from staticfree.core import report

TOKEN = "OwnerPlexToken_abcdefXYZ123"
SERVER_TOKEN = "ServerTokenQwerty98765"
HOOK = "HookSecret-zzzz-1111"


@pytest.fixture()
def env(tmp_path, tmp_db):
    class Env:
        config_dir = tmp_path
        log_dir = tmp_path / "logs"
    Env.log_dir.mkdir()
    db.execute("INSERT INTO accounts(id, username, title, token, is_admin, allowed) VALUES(1,'o','Owner',?,1,1)", (TOKEN,))
    db.set_setting("server", {"url": "http://10.0.0.5:32400", "token": SERVER_TOKEN, "machine_id": "m1", "name": "Den"})
    db.set_setting("hooks.secret", HOOK)
    db.set_setting("playlists.folder", r"D:\Media\Playlists")
    db.log_activity('Saved "Road Trip Mix" (12 items)')
    db.log_activity(f"Webhook called with key={HOOK} and X-Plex-Token={TOKEN}", level="error")
    (Env.log_dir / "staticfree.log").write_text(
        f"GET /playlists?X-Plex-Token={SERVER_TOKEN} 200\nopened D:\\Media\\Music\\ABBA\\Gold\\01 Waterloo.mp3\n",
        encoding="utf-8")
    return Env


@pytest.fixture(autouse=True)
def no_plex(monkeypatch):
    monkeypatch.setattr(report, "_plex", lambda: {"state": "ok", "version": "1.43.0", "platform": "Linux",
                                                  "answered_in_ms": 12, "secure": False})


def _all_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return "\n".join(z.read(n).decode("utf-8") for n in z.namelist())


def test_summary_first_and_no_secrets_anywhere(env):
    data, summary = report.build(env, "Saving a playlist hangs", "this morning", hide=False)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.namelist()[0] == "SUMMARY.txt"
        assert z.read("SUMMARY.txt").decode() == summary
        assert "logs/staticfree.log" in z.namelist()
    text = _all_text(data) + summary
    for secret in (TOKEN, SERVER_TOKEN, HOOK):
        assert secret not in text
    assert "Saving a playlist hangs" in summary and "1.43.0" in summary
    assert "Road Trip Mix" in text                         # titles stay unless hidden


def test_hide_titles_and_paths(env):
    data, summary = report.build(env, "Folder sync is wrong", "", hide=True, playlist="Road Trip Mix")
    text = _all_text(data)
    assert "Playlist: title-" in summary                    # the name typed in is hidden in the public summary
    assert "Road Trip Mix" not in text and "Waterloo" not in text and "ABBA" not in text
    assert "Media" not in text.replace("Media Server", "")      # D:\Media\... folders are placeholders
    assert "title-" in text and "folder-" in text
    assert "hidden (placeholders)" in summary


def test_playlist_trace(env, monkeypatch):
    db.execute("INSERT INTO snapshots(playlist_key, plex_user, title, reason, created_at, items) VALUES('55','owner',"
               "'Road Trip Mix','Before saving',1,'[1,2,3]')")
    monkeypatch.setattr("staticfree.tools.playlists.services.plexdata.list_playlists",
                        lambda user: [{"key": "55", "title": "Road Trip Mix", "type": "audio", "smart": False,
                                       "count": 3, "duration": 1, "updated": 2}])
    data, _ = report.build(env, "Wrong order", "", hide=False, playlist="road trip")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        trace = json.loads(z.read("playlist_trace.json"))
    assert trace["in_plex_now"][0]["key"] == "55" and trace["saved_versions"][0]["items"] == 3


def _server():
    db.set_setting("server", {"url": "http://10.0.0.5:32400", "token": "t", "machine_id": "m", "name": "Den"})


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class _Http:
    def __init__(self, answer):
        self.answer, self.sent = answer, None

    def post(self, url, **kw):
        self.sent = (url, kw)
        return self.answer(kw)


def test_send_counts_only_a_confirmed_copy(tmp_db):
    data = b"zipbytes"
    good = _Http(lambda kw: _Resp(200, {"report_id": "R-ABCD", "issue_url": "https://x/1", "stored": True,
                                        "sha256": hashlib.sha256(data).hexdigest()}))
    out = report.send(data, "summary", "It broke\nmore", http=good)
    assert out["report_id"] == "R-ABCD"
    url, kw = good.sent
    assert url.endswith("/v1/report/staticfree") and kw["data"]["title"] == "It broke"
    assert kw["data"]["install_id"].startswith("I-") and kw["data"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert kw["data"]["issue"] == "1"                        # a public issue unless the admin unticks it
    assert db.get_setting("reports_sent")[0]["report_id"] == "R-ABCD"
    report.send(data, "summary", "Private one", issue=False, http=good)
    assert good.sent[1]["data"]["issue"] == "0"

    bad = _Http(lambda kw: _Resp(200, {"report_id": "R-X", "stored": True, "sha256": "nope"}))
    with pytest.raises(report.ReportError):
        report.send(data, "summary", "x", http=bad)
    refused = _Http(lambda kw: _Resp(429, {"error": "Too many reports from this install today."}))
    with pytest.raises(report.ReportError, match="Too many"):
        report.send(data, "summary", "x", http=refused)


def test_install_id_is_made_once(tmp_db):
    a = report.install_id()
    assert a == report.install_id() and a.startswith("I-") and len(a) == 8


def test_only_the_admin_can_use_reports(app):
    _server()
    db.execute("INSERT INTO accounts(id, username, title, is_admin, allowed) VALUES(8,'u','User',0,1)")
    c = app.test_client()
    with c.session_transaction() as s:
        s["account_id"], s["csrf"] = 8, "t"
    assert c.get("/help").status_code == 403
    assert c.post("/api/report/build", json={"what": "x"}, headers={"X-CSRF-Token": "t"}).status_code == 403
    assert c.post("/api/report/send", json={}, headers={"X-CSRF-Token": "t"}).status_code == 403
    assert c.get("/api/report/download").status_code == 403


def test_help_page_for_the_admin(app):
    _server()
    db.execute("INSERT INTO accounts(id, username, title, is_admin, allowed) VALUES(7,'o','Owner',1,1)")
    c = app.test_client()
    with c.session_transaction() as s:
        s["account_id"], s["csrf"] = 7, "t"
    r = c.get("/help")
    assert r.status_code == 200 and b"Report a problem" in r.data and b"I-" in r.data
    assert c.post("/api/report/send", json={}, headers={"X-CSRF-Token": "t"}).status_code == 400   # nothing built yet
