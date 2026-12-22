"""Where the app keeps its data, and the few settings read from the environment.

Everything else lives in the settings table in the database so it can be changed from the UI.
StaticFree was called Plex Manager before v1.6.0 and Plex List before v1.7.0. Their environment variable
names (PL_*, PM_*) still work, and a data folder or database under an old name is moved to the
new name on first start.
"""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("staticfree")

# Earlier names, newest first: (env prefix, Windows folder, Linux folder, database file).
LEGACY = [("PL", "PlexList", "plexlist", "plexlist.db"), ("PM", "PlexManager", "plexmanager", "plexmanager.db")]


def _env(name: str, default: str | None = None) -> str | None:
    """SF_<name>, or the same setting under an earlier name."""
    for prefix in ["SF"] + [old[0] for old in LEGACY]:
        if v := os.environ.get(f"{prefix}_{name}"):
            return v
    return default


def _move_old(old: Path, new: Path) -> Path:
    """Move a pre-rename folder/file to its new name once. If that can't be done, keep using the old one."""
    if new.exists() or not old.exists():
        return new
    try:
        old.rename(new)
        return new
    except OSError:
        return old


def _move_first(olds: list[Path], new: Path) -> Path:
    """The newest old name that exists is moved; nothing is moved if the new name already exists."""
    for old in olds:
        if new.exists():
            return new
        if old.exists():
            return _move_old(old, new)
    return new


def _default_config_dir() -> Path:
    env = _env("CONFIG_DIR")
    if env:
        return Path(env)
    if Path("/config").is_dir() and sys.platform != "win32":
        return Path("/config")  # docker volume
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or str(Path.home()))
        return _move_first([base / old[1] for old in LEGACY], base / "StaticFree")
    base = Path.home() / ".config"
    return _move_first([base / old[2] for old in LEGACY], base / "staticfree")


def _db_path(config_dir: Path) -> Path:
    new = config_dir / "staticfree.db"
    if new.exists():
        return new
    for old_name in (old[3] for old in LEGACY):
        old = config_dir / old_name
        if old.exists():
            # SQLite's journal files must move with the database or recent writes are lost.
            for suffix in ("-wal", "-shm"):
                _move_old(Path(str(old) + suffix), Path(str(new) + suffix))
            return _move_old(old, new)
    return new


@dataclass(frozen=True)
class EnvConfig:
    config_dir: Path
    host: str
    port: int
    log_level: str
    db_path: Path

    @property
    def log_dir(self) -> Path:
        return self.config_dir / "logs"


def load_env_config() -> EnvConfig:
    config_dir = _default_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    # The image sets STATICFREE_DOCKER rather than SF_HOST/SF_PORT: an SF_ value baked into the image
    # would hide the PL_/PM_ settings of people upgrading from an older compose file.
    in_docker = bool(os.environ.get("STATICFREE_DOCKER")) or Path("/.dockerenv").exists()
    host = _env("HOST") or ("0.0.0.0" if in_docker else "127.0.0.1")
    port = int(_env("PORT", "8711"))
    log_level = (_env("LOG_LEVEL", "INFO") or "INFO").upper()
    cfg = EnvConfig(config_dir=config_dir, host=host, port=port, log_level=log_level, db_path=_db_path(config_dir))
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    return cfg
