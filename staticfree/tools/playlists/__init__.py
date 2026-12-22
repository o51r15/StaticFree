from flask import Blueprint

bp = Blueprint("playlists", __name__, template_folder="templates", static_folder="static",
               static_url_path="/playlists-static")

from . import routes  # noqa: E402,F401  (registers routes on bp)

# Background tasks: id -> (setting holding the interval in minutes, default minutes, what it does)
TASKS = {
    "playlists.links": ("playlists.sync_minutes", 10, "Update synced copies of shared playlists"),
    "playlists.folders": ("playlists.folder_minutes", 5, "Sync playlist files in the folder"),
    "playlists.progress": ("playlists.progress_minutes", 5, "Hide watched items (progress mode)"),
    "playlists.autosort": ("playlists.autosort_minutes", 5, "Keep sorted playlists in order"),
    "playlists.health": ("playlists.health_minutes", 60, "Put back items lost when files were replaced"),
}


def task_minutes(task_id: str) -> int:
    from ... import db
    setting, default, _ = TASKS[task_id]
    try:
        return max(1, int(db.get_setting(setting, default) or default))
    except ValueError:
        return default


def task_fn(task_id: str):
    from .services import autosort, folders, health, progress, sharing
    return {"playlists.links": sharing.sync_all, "playlists.folders": folders.run_all,
            "playlists.progress": progress.run_all, "playlists.autosort": autosort.run_all,
            "playlists.health": health.run_all}[task_id]


def start() -> None:
    """Register the playlist tool's background work and its webhook."""
    from ...core import hooks, scheduler
    for tid in TASKS:
        scheduler.register(tid, task_fn(tid), task_minutes(tid))
    hooks.register("arr", routes.arr_hook)
