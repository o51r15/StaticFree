"""End-to-end tests against a real Plex server. Run with:  pytest -m plex
Needs SF_TEST_TOKEN_FILE, SF_TEST_SERVER_ID and SF_TEST_MUSIC_SECTION (see helpers.py).
Only touches playlists whose names start with SFTEST-.
"""
import time

import pytest
from helpers import MUSIC_ROOT, MUSIC_SECTION, items, post, wait

pytestmark = pytest.mark.plex


def test_full_edit_cycle(client):
    c = client
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=20").get_json()["items"]
    leaves = post(c, "/playlists/api/expand", {"keys": [a["key"] for a in artists]})["items"]
    keys = list(dict.fromkeys(i["key"] for i in leaves))[:30]
    assert len(keys) >= 10

    # create
    res = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-cycle", "keys": keys})["job"])
    key = res["key"]
    pl, cur = items(c, key)
    assert cur == keys

    # reverse + drop two + add nothing
    target = list(reversed(keys))[2:]
    res = wait(c, post(c, f"/playlists/api/pl/{key}/sync", {"target": target, "base": pl["fingerprint"]})["job"])
    assert res["changed"] and res["removed"] == 2
    pl2, cur = items(c, key)
    assert cur == target

    # stale base is refused
    r = c.post(f"/playlists/api/pl/{key}/sync", json={"target": keys[:3], "base": pl["fingerprint"]},
               headers={"X-CSRF-Token": c.csrf})
    job = c.get(f"/api/jobs/{r.get_json()['job']}").get_json()
    while job["status"] in ("queued", "running"):
        time.sleep(0.2)
        job = c.get(f"/api/jobs/{job['id']}").get_json()
    assert job["status"] == "failed" and "changed somewhere else" in job["message"]

    # empty target is refused
    r = post(c, f"/playlists/api/pl/{key}/sync", {"target": [], "base": pl2["fingerprint"]})
    j = c.get(f"/api/jobs/{r['job']}").get_json()
    while j["status"] in ("queued", "running"):
        time.sleep(0.2)
        j = c.get(f"/api/jobs/{j['id']}").get_json()
    assert j["status"] == "failed"

    # history + restore the original
    hist = c.get(f"/playlists/api/pl/{key}/history").get_json()["history"]
    first = hist[-1]
    wait(c, post(c, f"/playlists/api/pl/{key}/restore/{first['id']}")["job"])
    _, cur = items(c, key)
    assert cur == keys

    # details
    post(c, f"/playlists/api/pl/{key}/details", {"title": "SFTEST-cycle-renamed", "summary": "hello"})
    pl3, _ = items(c, key)
    assert pl3["playlist"]["title"] == "SFTEST-cycle-renamed" and pl3["playlist"]["summary"] == "hello"

    # duplicate
    dup = wait(c, post(c, f"/playlists/api/pl/{key}/copy", {"title": "SFTEST-dup"})["job"])
    _, dcur = items(c, dup["key"])
    assert dcur == keys

    # delete + restore deleted
    r = c.delete(f"/playlists/api/pl/{dup['key']}", headers={"X-CSRF-Token": c.csrf})
    assert r.status_code == 200
    gone = [d for d in c.get("/playlists/api/deleted").get_json()["deleted"] if d["title"] == "SFTEST-dup"]
    assert gone
    back = wait(c, post(c, f"/playlists/api/deleted/{gone[0]['id']}/restore")["job"])
    _, bcur = items(c, back["key"])
    assert bcur == keys


def test_guest_user_playlists(client):
    users = client.get("/api/users").get_json()["users"]
    guest = next(u for u in users if u["title"].lower() == "guest")
    r = client.get(f"/playlists/api/list?user={guest['id']}")
    assert r.status_code == 200 and isinstance(r.get_json()["playlists"], list)


def test_random_edits_converge(client):
    """Many random add/remove/reorder rounds must always land on exactly the requested list."""
    import random
    c = client
    rnd = random.Random(7)
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=40&start=20").get_json()["items"]
    pool = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in artists]})["items"]))[:80]
    start = rnd.sample(pool, 25)
    key = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-random", "keys": start})["job"])["key"]
    for _ in range(6):
        pl, cur = items(c, key)
        target = [k for k in cur if rnd.random() > 0.2]
        extra = [k for k in pool if k not in target]
        target += rnd.sample(extra, min(len(extra), rnd.randint(0, 8)))
        rnd.shuffle(target)
        wait(c, post(c, f"/playlists/api/pl/{key}/sync", {"target": target, "base": pl["fingerprint"]})["job"])
        _, now = items(c, key)
        assert now == target


def test_smart_repoint(client):
    """Repointing a smart playlist rewrites its library section and keeps it a smart playlist."""
    from staticfree.core import plex as core_plex
    srv = core_plex.owner_server()
    music = srv.library.sectionByID(int(MUSIC_SECTION))
    other = next(s for s in srv.library.sections() if s.type == "artist" and str(s.key) != MUSIC_SECTION)
    sp = srv.createPlaylist("SFTEST-smart-repoint", smart=True, section=music, libtype="track", limit=5)
    try:
        post(client, f"/playlists/api/pl/{sp.ratingKey}/smart-repair", {"section": str(other.key)})
        r = client.get(f"/playlists/api/pl/{sp.ratingKey}").get_json()
        assert r["playlist"]["smart"]
        assert f"sections%2F{other.key}%2F" in r["playlist"]["content"] or f"sections/{other.key}/" in r["playlist"]["content"]
    finally:
        sp.delete()


def test_housekeeping_split_merge_mix_bulk(client):
    c = client
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=15&start=40").get_json()["items"]
    keys = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in artists]})["items"]))[:24]
    a = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-hk-a", "keys": keys[:14]})["job"])["key"]
    b = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-hk-b", "keys": keys[10:]})["job"])["key"]

    # split a into parts of 5 -> 3 parts, in order
    res = wait(c, post(c, f"/playlists/api/pl/{a}/split", {"count": 5})["job"])
    parts = [items(c, k)[1] for k in res["created"]]
    assert [len(p) for p in parts] == [5, 5, 4] and sum(parts, []) == keys[:14]

    # merge a + b -> union in order, overlap dropped
    m = wait(c, post(c, "/playlists/api/merge", {"playlists": [a, b], "title": "SFTEST-hk-merged"})["job"])
    assert items(c, m["key"])[1] == keys[:24]

    # mix two shows
    sections = c.get("/playlists/api/sections").get_json()["sections"]
    show_sec = next(s["key"] for s in sections if s["kind"] == "show")
    shows = c.get(f"/playlists/api/section/{show_sec}?size=2").get_json()["items"]
    mix = wait(c, post(c, "/playlists/api/mix", {"shows": [s["key"] for s in shows], "title": "SFTEST-hk-mix",
                                                  "block": 2})["job"])
    assert mix["count"] > 2

    # duplicates endpoint
    r = post(c, "/playlists/api/dupes", {"items": [
        {"key": "1", "type": "track", "artist": "A", "title": "X", "duration": 1000},
        {"key": "2", "type": "track", "artist": "a", "title": "X (Remastered)", "duration": 1500}]})
    assert r["groups"] == [[0, 1]]

    # bulk delete everything we made here
    made = [a, b, m["key"], mix["key"], *res["created"]]
    r = post(c, "/playlists/api/bulk-delete", {"playlists": made})
    assert sorted(r["deleted"]) == sorted(made)
    left = {p["key"] for p in c.get("/playlists/api/list").get_json()["playlists"]}
    assert not left & set(made)


def _import_files(c, name, data):
    import io
    r = c.post("/playlists/api/import/match", data={"files": (io.BytesIO(data), name), "kind": ""},
               headers={"X-CSRF-Token": c.csrf}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    return wait(c, r.get_json()["job"], 300)["sources"]


def test_export_import_roundtrip(client):
    if not MUSIC_ROOT:
        pytest.skip("set SF_TEST_MUSIC_ROOT to test path rewriting")
    c = client
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=10&start=60").get_json()["items"]
    keys = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in artists]})["items"]))[:20]
    key = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-export", "keys": keys})["job"])["key"]

    # m3u8 with paths swapped to a fake drive still matches every line (path-suffix matching)
    r = c.get(f"/playlists/api/pl/{key}/export?format=m3u8&paths=replace&find={MUSIC_ROOT}&replace=Z:\\Elsewhere")
    assert r.status_code == 200 and b"Z:\\Elsewhere" in r.data
    src = _import_files(c, "SFTEST-m3u.m3u8", r.data)[0]
    assert src["kind"] == "music" and src["counts"]["matched"] == len(keys)
    assert [row["key"] for row in src["rows"]] == keys

    # JSON backup format matches by GUID / tags
    r = c.get(f"/playlists/api/pl/{key}/export?format=json")
    src = _import_files(c, "x.json", r.data)[0]
    assert src["name"] == "SFTEST-export" and [row["key"] for row in src["rows"]] == keys

    # CSV export opens and has a header
    r = c.get(f"/playlists/api/pl/{key}/export?format=csv")
    assert r.data.decode("utf-8-sig").splitlines()[0].startswith("position,type,title")


def test_watchorder_text_import(client):
    c = client
    sections = c.get("/playlists/api/sections").get_json()["sections"]
    show_sec = next(s["key"] for s in sections if s["kind"] == "show")
    show = c.get(f"/playlists/api/section/{show_sec}?size=1").get_json()["items"][0]
    eps = post(c, "/playlists/api/expand", {"keys": [show["key"]]})["items"][:3]
    text = "\n".join(f"{e['show']} S{e['season']:02}E{e['episode']:02}" for e in eps) + "\nNo Such Show 1 1"
    r = post(c, "/playlists/api/import/match", {"text": text, "title": "SFTEST-wo"})
    src = wait(c, r["job"], 600)["sources"][0]
    assert [row["key"] for row in src["rows"][:3]] == [e["key"] for e in eps]
    assert src["rows"][3]["status"] == "missing"
    assert src["unresolved_shows"] == [{"name": "No Such Show", "lines": 1}]


def test_backup_zip(client):
    import io
    import zipfile
    c = client
    job = post(c, "/playlists/api/backup", {})["job"]
    res = wait(c, job, 300)
    r = c.get(f"/playlists/api/download/{res['file']}")
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert "README.txt" in names and any(n.endswith(".json") for n in names)


def test_share_linked_copy_follows_original(client):
    """Share a playlist with guest, keep it linked, change the original, and the copy follows."""
    c = client
    guest = next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=10&start=60").get_json()["items"]
    keys = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in artists]})["items"]))[:20]
    assert len(keys) >= 8
    src = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-share", "keys": keys[:8]})["job"])["key"]
    try:
        res = wait(c, post(c, f"/playlists/api/pl/{src}/share", {"users": [guest["id"]], "linked": True})["job"])
        r0 = res["results"][0]
        assert r0["ok"], r0
        dst = r0["key"]
        _, got = items(c, f"{dst}?user={guest['id']}")
        assert got == keys[:8]

        # The copy shows up as managed for guest, and the original shows the share count.
        gl = {p["key"]: p for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]}
        assert gl[dst]["managed"]
        ol = {p["key"]: p for p in c.get("/playlists/api/list").get_json()["playlists"]}
        assert ol[src]["shared_with"] == 1
        assert c.get(f"/playlists/api/pl/{dst}?user={guest['id']}").get_json()["playlist"]["managed_from"]

        # Change the original: reorder, drop one, add two, rename. A scheduled sync must follow it.
        _, cur = items(c, src)
        fp = c.get(f"/playlists/api/pl/{src}").get_json()["fingerprint"]
        target = list(reversed(cur[1:])) + keys[8:10]
        wait(c, post(c, f"/playlists/api/pl/{src}/sync", {"target": target, "base": fp})["job"])
        post(c, f"/playlists/api/pl/{src}/details", {"title": "SFTEST-share renamed"})
        counts = wait(c, post(c, "/playlists/api/links/sync-all")["job"])
        assert counts.get("synced") == 1, counts
        r, got = items(c, f"{dst}?user={guest['id']}")
        assert got == target
        assert r["playlist"]["title"] == "SFTEST-share renamed"

        # A pure reorder (same items) is also picked up.
        wait(c, post(c, f"/playlists/api/pl/{src}/sync",
                     {"target": list(reversed(target)), "base": c.get(f"/playlists/api/pl/{src}").get_json()["fingerprint"]})["job"])
        assert wait(c, post(c, "/playlists/api/links/sync-all")["job"]).get("synced") == 1
        assert items(c, f"{dst}?user={guest['id']}")[1] == list(reversed(target))
        # Nothing changed: nothing synced.
        assert not wait(c, post(c, "/playlists/api/links/sync-all")["job"]).get("synced")

        # Stop syncing and remove their copy.
        links = c.get(f"/playlists/api/pl/{src}/links").get_json()["links"]
        assert len(links) == 1 and links[0]["status"] == "ok"
        post(c, f"/playlists/api/links/{links[0]['id']}/remove", {"delete_copy": True})
        gl = {p["key"] for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]}
        assert dst not in gl
        assert not c.get(f"/playlists/api/pl/{src}/links").get_json()["links"]
    finally:
        for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]:
            if p["title"].startswith("SFTEST-"):
                c.delete(f"/playlists/api/pl/{p['key']}?user={guest['id']}", headers={"X-CSRF-Token": c.csrf})


def test_share_unlinked_copy(client):
    c = client
    guest = next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=4&start=80").get_json()["items"]
    keys = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in artists]})["items"]))[:6]
    src = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-share-once", "keys": keys})["job"])["key"]
    try:
        r0 = wait(c, post(c, f"/playlists/api/pl/{src}/share", {"users": [guest["id"]], "linked": False})["job"])["results"][0]
        assert r0["ok"], r0
        assert items(c, f"{r0['key']}?user={guest['id']}")[1] == keys
        assert not c.get(f"/playlists/api/pl/{src}/links").get_json()["links"]
    finally:
        for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]:
            if p["title"].startswith("SFTEST-"):
                c.delete(f"/playlists/api/pl/{p['key']}?user={guest['id']}", headers={"X-CSRF-Token": c.csrf})


def test_share_smart_playlist(client):
    """A smart playlist is shared as rules: their copy is smart too and Plex fills it."""
    from staticfree.core import plex
    c = client
    guest = next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")
    srv = plex.owner_server()
    sec = srv.library.sectionByID(int(MUSIC_SECTION))
    smart = srv.createPlaylist("SFTEST-smart", section=sec, smart=True, libtype="track", limit=15, sort="titleSort")
    try:
        r0 = wait(c, post(c, f"/playlists/api/pl/{smart.ratingKey}/share", {"users": [guest["id"]], "linked": True})["job"])["results"][0]
        assert r0["ok"], r0
        r, got = items(c, f"{r0['key']}?user={guest['id']}")
        assert r["playlist"]["smart"] and len(got) == 15
        assert not c.get(f"/playlists/api/pl/{smart.ratingKey}/links").get_json()["links"]  # rules need no syncing
    finally:
        for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]:
            if p["title"].startswith("SFTEST-"):
                c.delete(f"/playlists/api/pl/{p['key']}?user={guest['id']}", headers={"X-CSRF-Token": c.csrf})


def _episodes(section_title, n):
    from staticfree.core import plex
    from staticfree.tools.playlists.services import plexdata
    sec = next(s["key"] for s in plexdata.sections(plex.OWNER) if s["title"] == section_title)
    mc = plexdata.get_json(plexdata.server(plex.OWNER), f"/library/sections/{sec}/all",
                           {"type": 4, "X-Plex-Container-Start": 0, "X-Plex-Container-Size": n})
    return [str(m["ratingKey"]) for m in mc.get("Metadata", [])]


def test_share_respects_library_access(client):
    """Guest can see 'TV Shows' but not 'Anime'. A playlist only from Anime must not be shared (no dead
    playlist); a mixed one gives guest only the TV Shows part, and says so."""
    c = client
    guest = next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")
    anime, tv = _episodes("Anime", 4), _episodes("TV Shows", 4)
    assert len(anime) == 4 and len(tv) == 4
    only_anime = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-noaccess", "keys": anime})["job"])["key"]
    mixed = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-mixed", "keys": anime[:2] + tv})["job"])["key"]
    try:
        acc = c.get(f"/playlists/api/pl/{only_anime}/access").get_json()["access"][guest["id"]]
        assert acc["available"] == 0 and "Anime" in acc["missing"]
        before = {p["key"] for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]}
        r0 = wait(c, post(c, f"/playlists/api/pl/{only_anime}/share", {"users": [guest["id"]], "linked": True})["job"])
        r0 = r0["results"][0]
        assert not r0["ok"] and "Anime" in r0["error"]
        after = {p["key"] for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]}
        assert after == before, "a dead playlist was left in guest's account"
        assert not c.get(f"/playlists/api/pl/{only_anime}/links").get_json()["links"]

        acc = c.get(f"/playlists/api/pl/{mixed}/access").get_json()["access"][guest["id"]]
        assert acc["available"] == 4 and acc["total"] == 6
        r1 = wait(c, post(c, f"/playlists/api/pl/{mixed}/share", {"users": [guest["id"]], "linked": True})["job"])
        r1 = r1["results"][0]
        assert r1["ok"] and r1["skipped"] == 2 and r1["missing"] == ["Anime"]
        assert items(c, f"{r1['key']}?user={guest['id']}")[1] == tv
        # The linked copy keeps following the parts guest can see.
        fp = c.get(f"/playlists/api/pl/{mixed}").get_json()["fingerprint"]
        wait(c, post(c, f"/playlists/api/pl/{mixed}/sync", {"target": tv[::-1] + anime[:2], "base": fp})["job"])
        assert wait(c, post(c, "/playlists/api/links/sync-all")["job"]).get("synced") == 1
        assert items(c, f"{r1['key']}?user={guest['id']}")[1] == tv[::-1]
        link = c.get(f"/playlists/api/pl/{mixed}/links").get_json()["links"][0]
        assert link["status"] == "ok" and link["message"].startswith("2 items")
    finally:
        for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]:
            if p["title"].startswith("SFTEST-"):
                c.delete(f"/playlists/api/pl/{p['key']}?user={guest['id']}", headers={"X-CSRF-Token": c.csrf})


def test_copy_to_self_and_guest_in_one_go(client):
    """'Copy to…' is one action: a second copy for yourself and a copy for someone else together."""
    c = client
    guest = next(u for u in c.get("/api/users").get_json()["users"] if u["title"].lower() == "guest")
    arts = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=3&start=240").get_json()["items"]
    keys = list(dict.fromkeys(i["key"] for i in post(c, "/playlists/api/expand",
                                                       {"keys": [a["key"] for a in arts]})["items"]))[:5]
    src = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-copyto", "keys": keys})["job"])["key"]
    try:
        res = wait(c, post(c, f"/playlists/api/pl/{src}/share", {"users": ["owner", guest["id"]], "linked": True})["job"])
        by = {r["user"]: r for r in res["results"]}
        assert by["owner"]["ok"] and by[guest["id"]]["ok"]
        mine = c.get(f"/playlists/api/pl/{by['owner']['key']}").get_json()
        assert mine["playlist"]["title"] == "SFTEST-copyto (copy)" and [i["key"] for i in mine["items"]] == keys
        cards = {p["key"]: p for p in c.get("/playlists/api/list").get_json()["playlists"]}
        assert cards[src]["shared_with"] == 2 and cards[by["owner"]["key"]]["follows"] == 'Updates from "SFTEST-copyto"'
        fp = c.get(f"/playlists/api/pl/{src}").get_json()["fingerprint"]
        wait(c, post(c, f"/playlists/api/pl/{src}/sync", {"target": keys[::-1], "base": fp})["job"])
        assert wait(c, post(c, "/playlists/api/links/sync-all")["job"]).get("synced") == 2
        assert items(c, by["owner"]["key"])[1] == keys[::-1]
        assert items(c, f"{by[guest['id']]['key']}?user={guest['id']}")[1] == keys[::-1]
    finally:
        for p in c.get(f"/playlists/api/list?user={guest['id']}").get_json()["playlists"]:
            if p["title"].startswith("SFTEST-"):
                c.delete(f"/playlists/api/pl/{p['key']}?user={guest['id']}", headers={"X-CSRF-Token": c.csrf})
