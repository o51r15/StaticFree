import pytest

from staticfree import db


@pytest.fixture()
def tmp_db(tmp_path):
    db.init_db(tmp_path / "test.db")
    return tmp_path / "test.db"


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SF_CONFIG_DIR", str(tmp_path))
    from staticfree.app import create_app
    app = create_app()
    app.config["TESTING"] = True
    return app
