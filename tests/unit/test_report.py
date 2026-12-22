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
                                                  "answered_in_ms": 12,
                                                  "connection": report.connection("http://10.0.0.5:32400")})
    monkeypatch.setattr("staticfree.core.plex.list_users", lambda force=False: [
        {"id": "owner", "title": "Owner", "kind": "owner"},
        {"id": "21", "title": "reginaas1", "kind": "friend", "protected": False},
        {"id": "22", "title": "Kid Room", "kind": "home", "protected": True}])
    monkeypatch.setattr("staticfree.tools.playlists.services.plexdata.sections",
                        lambda user: [{"key": "1", "title": "Music", "kind": "music"},
                                      {"key": "2", "title": "Grandma Videos", "kind": "movie"}])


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


def test_no_home_addresses(env):
    pd = "96-43-215-11.f82f23d3a0774baeabbe5d4da13c42ea.plex.direct"
    with open(env.log_dir / "staticfree.log", "a", encoding="utf-8") as f:
        f.write(f"sync link 3 failed: HTTPSConnectionPool(host='{pd}', port=32400)\n"
                "also https://192-168-1-9.f82f23d3a0774baeabbe5d4da13c42ea.plex.direct:32400/ and http://8.8.4.4:32400/\n"
                "and the local one http://192.168.1.9:32400/\n")
    data, summary = report.build(env, "x", "", hide=False)
    text = _all_text(data) + summary
    assert "96-43-215-11" not in text and "f82f23d3a0774baeabbe5d4da13c42ea" not in text and "8.8.4.4" not in text
    assert "public-address.plex.direct" in text and "lan-address.plex.direct" in text
    assert "http://public-address:32400" in text
    assert "192.168.1.9:32400" in text                       # LAN addresses say nothing about where someone lives


def test_connection_kinds():
    assert report.connection("http://192.168.1.9:32400")["how"] == "local address"
    assert report.connection("https://96-43-215-11.abc.plex.direct:32400")["how"] == "public address"
    assert report.connection("https://96-43-215-11.abc.plex.direct:8443")["how"] == "Plex relay"
    assert report.connection("https://plex.example.org")["how"] == "host name"


def test_people_names_hidden(env):
    db.execute("INSERT INTO jobs(id, kind, title, status, message, created_at) VALUES('j1','x','Repair','done',"
               "'Checking reginaas1: Arrowverse',1)")
    data, summary = report.build(env, "x", "", hide=False)
    assert "reginaas1" in _all_text(data)                   # kept unless hidden
    assert "1 Home, 1 friends" in summary and "2 libraries" in summary
    data, summary = report.build(env, "x", "", hide=True)
    text = _all_text(data) + summary
    assert "reginaas1" not in text and "Kid Room" not in text and "Grandma Videos" not in text
    assert "person-" in text and "library-" in text
    assert report.Hider().text("A file named Kids Mix.m3u8 is already there") == \
        "A file named Kids file-1.m3u8 is already there"          # bare playlist file names too
    db.execute("INSERT INTO snapshots(playlist_key, plex_user, title, reason, created_at, items) VALUES('5','owner',"
               "'Kids Mix','x',1,'[]')")
    db.log_activity("Kids Mix had 2 items put back")
    data, _ = report.build(env, "x", "", hide=True)
    assert "Kids Mix" not in _all_text(data)                 # titles StaticFree knows, wherever they turn up
    people = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("people.json"))
    assert {p["kind"] for p in people} == {"owner", "friend", "home"}


def test_settings_show_what_is_in_use(env):
    data, _ = report.build(env, "x", "", hide=False)
    s = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("settings.json"))
    assert s["job_every_minutes"]["Update synced copies of shared playlists"] == 10
    assert s["playlist_folder_paths"] == "plex" and s["repair_checks_playlists_of"] == "all"
    assert s["webhook_set_up"] is True


def test_copies_with_problems_and_browser(env):
    for i, st in enumerate(("ok", "error", "error")):
        db.execute("INSERT INTO links(src_user, src_key, dst_user, dst_key, title, status, message, created_at) "
                   "VALUES('owner',?,'21',?,'Mix',?,'The original playlist was deleted.',1)", (str(i), str(i + 9), st))
    _, summary = report.build(env, "x", "", hide=False, client="Mozilla/5.0 (iPhone)")
    assert "3 copies kept updated (2 with a problem)" in summary
    assert "Browser: Mozilla/5.0 (iPhone)" in summary and "via local address" in summary


def test_trace_looks_in_everyones_playlists(env, monkeypatch):
    monkeypatch.setattr("staticfree.tools.playlists.services.plexdata.list_playlists",
                        lambda user: [{"key": "77", "title": "Road Trip Mix"}] if user == "21" else [])
    data, _ = report.build(env, "x", "", hide=False, playlist="road trip")
    trace = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("playlist_trace.json"))
    assert [p["user"] for p in trace["in_plex_now"]] == ["21"]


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


def test_build_through_the_page_records_the_browser(app):
    """The build runs as a background job, after the request is over: what it needs from the request is read first."""
    import time

    from staticfree.core import jobs
    _server()
    db.execute("INSERT INTO accounts(id, username, title, is_admin, allowed) VALUES(7,'o','Owner',1,1)")
    c = app.test_client()
    with c.session_transaction() as s:
        s["account_id"], s["csrf"] = 7, "t"
    r = c.post("/api/report/build", json={"what": "x"}, headers={"X-CSRF-Token": "t", "User-Agent": "TestPhone/1"})
    job_id = r.get_json()["job"]
    for _ in range(100):
        j = jobs.get(job_id)
        if j and j["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "done", j.get("message")
    assert "Browser: TestPhone/1" in j["result"]["summary"]
