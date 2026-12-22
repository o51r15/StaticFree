"""Live tests for smart playlists from rules, keep-sorted, add-to-playlist, suggestions and folders.
Only creates and deletes playlists named SFTEST-*. Run with:  pytest -m plex
"""
import pytest
from helpers import MUSIC_SECTION, items, post, wait

from staticfree.tools.playlists.services import autosort

pytestmark = pytest.mark.plex

SPEC = {"kind": "music", "section": MUSIC_SECTION, "match": "all", "order": "title", "limit": 10,
        "rules": [{"field": "added", "op": "within", "amount": 50, "unit": "years"}]}


def _delete(c, key):
    c.delete(f"/playlists/api/pl/{key}", headers={"X-CSRF-Token": c.csrf})


def _tracks(c, n):
    artists = c.get(f"/playlists/api/section/{MUSIC_SECTION}?size=20").get_json()["items"]
    leaves = post(c, "/playlists/api/expand", {"keys": [a["key"] for a in artists]})["items"]
    keys = list(dict.fromkeys(i["key"] for i in leaves))
    assert len(keys) >= n
    return keys[:n]


def test_smart_preview_create_update(client):
    c = client
    prev = post(c, "/playlists/api/smart/preview", {"spec": SPEC})
    assert prev["count"] == 10 and len(prev["items"]) == 10 and prev["total"] >= 10

    made = []
    try:
        live = wait(c, post(c, "/playlists/api/smart/create", {"spec": SPEC, "title": "SFTEST-smart", "live": True})["job"])
        made.append(live["key"])
        pl, cur = items(c, live["key"])
        assert pl["playlist"]["smart"] and len(cur) == 10
        assert pl["playlist"]["rules"]["spec"]["limit"] == 10

        wait(c, post(c, f"/playlists/api/smart/{live['key']}/update", {"spec": {**SPEC, "limit": 5}})["job"])
        pl, cur = items(c, live["key"])
        assert len(cur) == 5 and pl["playlist"]["rules"]["spec"]["limit"] == 5

        once = wait(c, post(c, "/playlists/api/smart/create", {"spec": SPEC, "title": "SFTEST-smart-once", "live": False})["job"])
        made.append(once["key"])
        pl, cur = items(c, once["key"])
        assert not pl["playlist"]["smart"]
        assert cur == [i["key"] for i in prev["items"]]   # same items, same order as the preview
    finally:
        for k in made:
            _delete(c, k)


def test_bad_rule_is_refused_plainly(client):
    r = client.post("/playlists/api/smart/preview", json={"spec": {**SPEC, "rules": [{"field": "year", "op": "is", "value": "x"}]}},
                    headers={"X-CSRF-Token": client.csrf})
    assert r.status_code == 400 and "number" in r.get_data(as_text=True)


def test_keep_sorted_append_and_suggest(client):
    c = client
    keys = _tracks(c, 12)
    res = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-sorted", "keys": keys[:10]})["job"])
    key = res["key"]
    try:
        out = wait(c, post(c, f"/playlists/api/pl/{key}/autosort", {"mode": "title"})["job"])
        assert out["status"]["mode"] == "title"
        pl, cur = items(c, key)
        assert cur == autosort.order(pl["items"], "title")
        assert pl["playlist"]["autosort"]["mode"] == "title"

        # add to playlist: two new, one already there
        added = wait(c, post(c, f"/playlists/api/pl/{key}/append", {"keys": [keys[10], keys[11], keys[0]]})["job"])
        assert added == {"added": 2, "already": 1}
        _, cur = items(c, key)
        assert len(cur) == 12 and set(cur) == set(keys)

        # turning it off
        out = wait(c, post(c, f"/playlists/api/pl/{key}/autosort", {"mode": None})["job"])
        pl, _ = items(c, key)
        assert not pl["playlist"].get("autosort")

        sugg = c.get(f"/playlists/api/pl/{key}/suggest").get_json()
        assert "items" in sugg
        assert not set(s["key"] for s in sugg["items"]) & set(keys)   # never suggests what's already in it
    finally:
        _delete(c, key)


def test_folders(client):
    c = client
    keys = _tracks(c, 3)
    key = wait(c, post(c, "/playlists/api/create", {"title": "SFTEST-foldered", "keys": keys})["job"])["key"]
    fid = None
    try:
        fid = post(c, "/playlists/api/folders", {"name": "SFTEST folder"})["id"]
        r = c.post("/playlists/api/folders", json={"name": "SFTEST folder"}, headers={"X-CSRF-Token": c.csrf})
        assert r.status_code == 400   # duplicate name
        post(c, "/playlists/api/folders/assign", {"keys": [key], "folder": fid})
        mine = {p["key"]: p for p in c.get("/playlists/api/list").get_json()["playlists"]}
        assert mine[str(key)]["folder"] == fid
        post(c, f"/playlists/api/folders/{fid}/rename", {"name": "SFTEST folder 2"})
        assert any(f["name"] == "SFTEST folder 2" for f in c.get("/playlists/api/folders").get_json()["folders"])
        post(c, "/playlists/api/folders/assign", {"keys": [key], "folder": None})
        mine = {p["key"]: p for p in c.get("/playlists/api/list").get_json()["playlists"]}
        assert not mine[str(key)]["folder"]
    finally:
        if fid:
            post(c, f"/playlists/api/folders/{fid}/delete")
        _delete(c, key)
    assert not any(f["id"] == fid for f in c.get("/playlists/api/folders").get_json()["folders"])
