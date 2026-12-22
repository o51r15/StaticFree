"""The signed-in test client for live tests (one per test module)."""
import os
import re
from pathlib import Path

import pytest
from helpers import MUSIC_SECTION, SERVER_ID, TOKEN_FILE


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    if not (TOKEN_FILE and SERVER_ID and MUSIC_SECTION) or not Path(TOKEN_FILE).exists():
        pytest.skip("set SF_TEST_TOKEN_FILE, SF_TEST_SERVER_ID and SF_TEST_MUSIC_SECTION to run live tests")
    os.environ["SF_CONFIG_DIR"] = str(tmp_path_factory.mktemp("cfg"))
    from staticfree.app import create_app
    app = create_app()
    c = app.test_client()
    html = c.get("/login").get_data(as_text=True)
    csrf = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    token = Path(TOKEN_FILE).read_text().strip().split("=")[-1].strip()
    r = c.post("/auth/manual", data={"token": token, "csrf_token": csrf})
    assert r.status_code == 200
    csrf = r.get_json()["csrf"]       # signing in starts a fresh session
    servers = c.get("/setup/servers").get_json()["servers"]
    mid = next(s["machine_id"] for s in servers if s["machine_id"].startswith(SERVER_ID))
    assert c.post("/setup", json={"machine_id": mid}, headers={"X-CSRF-Token": csrf}).status_code == 200
    c.csrf = csrf
    yield c
    for p in c.get("/playlists/api/list").get_json()["playlists"]:
        if p["title"].startswith("SFTEST-"):
            c.delete(f"/playlists/api/pl/{p['key']}", headers={"X-CSRF-Token": csrf})
