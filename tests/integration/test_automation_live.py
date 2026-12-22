"""Live tests for the background jobs. Only SFTEST- playlists; watch state is changed only for the
'guest' test user and put back afterwards."""
import json
import time

import pytest
from helpers import MUSIC_SECTION, items, post, wait

pytestmark = pytest.mark.plex


def _tracks(c, start, n):
    arts = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=6&start={start}").get_json()["items"]
    leaves = post(c, "/playlists/api/expand", {"keys": [a["key"] for a in arts]})["items"]
    return list(dict.fromkeys(i["key"] for i in leaves))[:n]


def _guest(c):
    return next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")


def _cleanup_guest(c, gid):
    for p in c.get(f"/playlists/api/list?user={gid}").get_json()["playlists"]:
        if p["title"].startswith("SFTEST-"):
            c.delete(f"/playlists/api/pl/{p['key']}?user={gid}", headers={"X-CSRF-Token": c.csrf})


def test_progress_mode(client):
    from staticfree.core import plex
    c = client
    gid = _guest(c)["id"]
    keys = _tracks(c, 110, 6)
    key = wait(c, post(c, f"/playlists/api/create?user={gid}", {"title": "SFTEST-progress", "keys": keys})["job"])["key"]
    srv = plex.user_server(gid)

    def scrobble(k, on):
        r = srv._session.get(srv.url("/:/scrobble" if on else "/:/unscrobble"), timeout=30,
                             params={"key": k, "identifier": "com.plexapp.plugins.library"},
                             headers={"X-Plex-Token": srv._token})
        assert r.status_code == 200
    try:
        scrobble(keys[1], True)   # played before progress mode: must stay (rewatch / old music plays)
        wait(c, post(c, f"/playlists/api/pl/{key}/progress?user={gid}", {"on": True})["job"])
        pl = c.get(f"/playlists/api/pl/{key}?user={gid}").get_json()["playlist"]
        assert pl["progress"]["total"] == 6 and pl["progress"]["left"] == 6
        scrobble(keys[0], True)
        scrobble(keys[2], True)
        wait(c, post(c, "/playlists/api/automation/run/playlists.progress")["job"])
        assert items(c, f"{key}?user={gid}")[1] == [keys[1]] + keys[3:]
        # Reset puts everything back in the remembered order.
        wait(c, post(c, f"/playlists/api/pl/{key}/progress/reset?user={gid}")["job"])
        assert items(c, f"{key}?user={gid}")[1] == keys
        # Turning off restores and forgets.
        wait(c, post(c, "/playlists/api/automation/run/playlists.progress")["job"])
        wait(c, post(c, f"/playlists/api/pl/{key}/progress?user={gid}", {"on": False})["job"])
        assert items(c, f"{key}?user={gid}")[1] == keys
        assert c.get(f"/playlists/api/pl/{key}?user={gid}").get_json()["playlist"]["progress"] is None
    finally:
        for k in keys:
            scrobble(k, False)
        _cleanup_guest(c, gid)


def test_repair_puts_back_replaced_item(client):
    """Simulate an upgrade: the baseline says an item that no longer exists (fake key) with the GUID
    of a real track used to be at position 2. The check must put the real track back there."""
    from staticfree import db
    from staticfree.core import plex
    from staticfree.tools.playlists.services import health, plexdata
    c = client
    keys = _tracks(c, 130, 30)
    srv = plexdata.server(plex.OWNER)
    meta_of = {str(m["ratingKey"]): m for m in plexdata.get_json(srv, "/library/metadata/" + ",".join(keys))["Metadata"]}
    # Only items Plex matched to its own catalogue (plex:// GUID) can be found again after a swap.
    real = next(k for k in keys if (meta_of[k].get("guid") or "").startswith("plex://"))
    start = [k for k in keys if k != real][:5]
    key = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-repair", "keys": start})["job"])["key"]
    pl = plexdata.get_playlist(plex.OWNER, key)
    assert health.check_playlist(plex.OWNER, pl)["result"] == "recorded"
    row = db.query_one("SELECT items FROM baselines WHERE user=? AND pl_key=?", (plex.OWNER, key))
    base = json.loads(row["items"])
    meta = meta_of[real]
    fake = {"key": "999999991", "guid": meta["guid"], "type": "track", "section": str(meta["librarySectionID"]),
            "title": meta["title"]}
    base.insert(2, fake)
    db.execute("UPDATE baselines SET items=?, sig='x' WHERE user=? AND pl_key=?", (json.dumps(base), plex.OWNER, key))
    # A key someone removed on purpose (still exists) must not come back.
    db_items = json.loads(db.query_one("SELECT items FROM baselines WHERE pl_key=?", (key,))["items"])
    assert len(db_items) == 6
    r = health.check_playlist(plex.OWNER, plexdata.get_playlist(plex.OWNER, key))
    assert r["result"] == "repaired" and r["repaired"][0]["new"] == real
    assert items(c, key)[1] == start[:2] + [real] + start[2:]

    # Now the user removes an item on purpose: nothing is put back.
    fp = c.get(f"/playlists/api/pl/{key}").get_json()["fingerprint"]
    after = items(c, key)[1]
    wait(c, post(c, f"/playlists/api/pl/{key}/sync", {"target": after[1:], "base": fp})["job"])
    r = health.check_playlist(plex.OWNER, plexdata.get_playlist(plex.OWNER, key))
    assert r["result"] == "recorded"
    assert items(c, key)[1] == after[1:]


def test_folder_sync(client, tmp_path):
    c = client
    keys = _tracks(c, 150, 6)
    src = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-folder-out", "keys": keys})["job"])["key"]
    post(c, "/playlists/api/automation/settings", {"folder": str(tmp_path), "folder_style": "plex"})
    try:
        # out: Plex -> file
        res = wait(c, post(c, "/playlists/api/folder/link", {"key": src})["job"])
        assert res["result"] == "synced", res
        out = tmp_path / "SFTEST-folder-out.m3u8"
        lines = [ln for ln in out.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
        assert len(lines) == 6
        # A change in Plex is written out on the next run; no change, no write.
        fp = c.get(f"/playlists/api/pl/{src}").get_json()["fingerprint"]
        wait(c, post(c, f"/playlists/api/pl/{src}/sync", {"target": keys[::-1], "base": fp})["job"])
        assert wait(c, post(c, "/playlists/api/automation/run/playlists.folders")["job"]).get("synced") == 1
        lines2 = [ln for ln in out.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
        assert lines2 == lines[::-1]
        assert not wait(c, post(c, "/playlists/api/automation/run/playlists.folders")["job"]).get("synced")

        # in: file -> Plex. Use the written file's paths, a subset in a new order.
        (tmp_path / "SFTEST-folder-in.m3u").write_text("#EXTM3U\n" + "\n".join([lines[4], lines[0], lines[2]]) + "\n",
                                                        encoding="utf-8")
        files = {f["file"]: f for f in c.get("/playlists/api/automation").get_json()["files"]}
        assert "SFTEST-folder-in.m3u" in files and files["SFTEST-folder-out.m3u8"]["link"]["direction"] == "out"
        res = wait(c, post(c, "/playlists/api/folder/link", {"file": "SFTEST-folder-in.m3u"})["job"], timeout=300)
        link = res["link"]
        assert res["result"] == "synced", link
        assert items(c, link["pl_key"])[1] == [keys[4], keys[0], keys[2]]   # lines[i] is keys[i]
        # Edit the file: Plex follows.
        time.sleep(1)
        (tmp_path / "SFTEST-folder-in.m3u").write_text("#EXTM3U\n" + "\n".join([lines[1], lines[4]]) + "\n", encoding="utf-8")
        wait(c, post(c, "/playlists/api/automation/run/playlists.folders")["job"], timeout=300)
        assert items(c, link["pl_key"])[1] == [keys[1], keys[4]]
        # Path tricks are refused.
        r = c.post("/playlists/api/folder/link", json={"file": "../evil.m3u"}, headers={"X-CSRF-Token": c.csrf})
        job = r.get_json()["job"]
        end = time.time() + 30
        while (j := c.get(f"/api/jobs/{job}").get_json())["status"] not in ("done", "failed") and time.time() < end:
            time.sleep(0.2)
        assert j["status"] == "failed"
    finally:
        for lk in c.get("/playlists/api/automation").get_json()["folder_links"]:
            post(c, f"/playlists/api/folder/{lk['id']}/remove")
        post(c, "/playlists/api/automation/settings", {"folder": ""})


def test_webhook(client):
    c = client
    assert c.post("/hooks/arr", json={"eventType": "Test"}).status_code == 401
    assert c.post("/hooks/arr?key=wrong", json={"eventType": "Test"}).status_code == 401
    key = c.get("/api/hooks/secret").get_json()["secret"]
    r = c.post(f"/hooks/arr?key={key}", json={"eventType": "Test"})
    assert r.status_code == 202 and r.get_json()["ok"]
    r = c.post("/hooks/arr", json={"eventType": "Download"}, headers={"X-Api-Key": key})
    assert r.status_code == 202
    assert c.post("/hooks/nope", json={}, headers={"X-Api-Key": key}).status_code == 404
