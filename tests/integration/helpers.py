"""Shared helpers for the live (pytest -m plex) tests."""
import os
import time

# Set these to run the live tests; without them the tests are skipped.
TOKEN_FILE = os.environ.get("SF_TEST_TOKEN_FILE", "")      # a file holding a Plex token
SERVER_ID = os.environ.get("SF_TEST_SERVER_ID", "")        # start of the server's machine id
MUSIC_SECTION = os.environ.get("SF_TEST_MUSIC_SECTION", "")  # id of a music library
MUSIC_ROOT = os.environ.get("SF_TEST_MUSIC_ROOT", "")      # folder the music library's files live under


def post(c, url, body=None):
    r = c.post(url, json=body or {}, headers={"X-CSRF-Token": c.csrf})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def wait(c, job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/jobs/{job_id}").get_json()
        if j["status"] == "done":
            return j["result"]
        assert j["status"] != "failed", j["message"]
        time.sleep(0.3)
    raise AssertionError("job timed out")


def items(c, key):
    r = c.get(f"/playlists/api/pl/{key}").get_json()
    return r, [i["key"] for i in r["items"]]
