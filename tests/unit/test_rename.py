"""Installs from before the StaticFree name (Plex Manager until 1.6.0, Plex List until 1.7.0) keep their
data, and their environment variable names keep working."""
import sqlite3

import pytest

from staticfree import APP_NAME, config

ENV = ("CONFIG_DIR", "PORT", "HOST", "LOG_LEVEL")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for prefix in ("SF", "PL", "PM"):
        for k in ENV:
            monkeypatch.delenv(f"{prefix}_{k}", raising=False)


def test_name():
    assert APP_NAME == "StaticFree"


@pytest.mark.parametrize("prefix", ["PL", "PM"])
def test_old_env_vars_still_work(monkeypatch, tmp_path, prefix):
    monkeypatch.setenv(f"{prefix}_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv(f"{prefix}_PORT", "9123")
    cfg = config.load_env_config()
    assert cfg.config_dir == tmp_path and cfg.port == 9123
    monkeypatch.setenv("SF_PORT", "9200")           # the new name wins
    assert config.load_env_config().port == 9200


def _db(path, value):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(x)")
    con.execute("INSERT INTO t VALUES (?)", (value,))
    con.commit()
    con.close()


@pytest.mark.parametrize("old_name", ["plexlist.db", "plexmanager.db"])
def test_old_database_is_moved_with_its_journal(tmp_path, old_name):
    old = tmp_path / old_name
    _db(old, 42)
    (tmp_path / f"{old_name}-wal").write_bytes(b"")
    p = config._db_path(tmp_path)
    assert p == tmp_path / "staticfree.db" and p.exists() and not old.exists()
    assert (tmp_path / "staticfree.db-wal").exists()
    assert sqlite3.connect(p).execute("SELECT x FROM t").fetchone() == (42,)


def test_newest_old_database_wins(tmp_path):
    _db(tmp_path / "plexlist.db", 2)        # the more recent install
    _db(tmp_path / "plexmanager.db", 1)
    p = config._db_path(tmp_path)
    assert sqlite3.connect(p).execute("SELECT x FROM t").fetchone() == (2,)
    assert (tmp_path / "plexmanager.db").exists()   # never deleted


def test_new_database_is_left_alone(tmp_path):
    (tmp_path / "staticfree.db").write_bytes(b"new")
    (tmp_path / "plexlist.db").write_bytes(b"old")
    assert config._db_path(tmp_path) == tmp_path / "staticfree.db"
    assert (tmp_path / "plexlist.db").read_bytes() == b"old"   # never overwrite or delete


@pytest.mark.parametrize("old_name", ["plexlist", "plexmanager"])
def test_old_data_folder_is_moved(tmp_path, old_name):
    old, new = tmp_path / old_name, tmp_path / "staticfree"
    old.mkdir()
    (old / "keep.txt").write_text("x")
    assert config._move_first([tmp_path / "plexlist", tmp_path / "plexmanager"], new) == new
    assert (new / "keep.txt").read_text() == "x" and not old.exists()
    assert config._move_first([tmp_path / "plexlist"], new) == new      # second start: nothing to do


def test_image_does_not_hide_old_env_vars():
    """An SF_ setting baked into the Docker image would beat a PL_PORT/PM_HOST from an older compose file."""
    from pathlib import Path
    dockerfile = (Path(__file__).parents[2] / "Dockerfile").read_text()
    env_block = dockerfile.split("ENV", 1)[1].split("\n\n", 1)[0]
    assert "SF_" not in env_block and "STATICFREE_DOCKER" in env_block


def test_container_flag_listens_everywhere(monkeypatch, tmp_path):
    monkeypatch.setenv("SF_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("STATICFREE_DOCKER", "1")
    assert config.load_env_config().host == "0.0.0.0"
    monkeypatch.setenv("PL_HOST", "10.0.0.5")       # an old compose file's setting still applies
    assert config.load_env_config().host == "10.0.0.5"
