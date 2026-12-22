"""Background jobs with progress the UI can poll.

Long Plex operations (saving a new order, imports, copies) run here so the page never hangs.
Jobs run one at a time per playlist so two edits can't fight over the same list.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .. import db

log = logging.getLogger("staticfree.jobs")
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="pm-job")
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class Job:
    def __init__(self, job_id: str):
        self.id = job_id
        self._last_write = 0.0

    def progress(self, done: int, total: int | None = None, message: str | None = None) -> None:
        now = time.time()
        if now - self._last_write < 0.25 and (total is None or done < total):
            return  # throttle db writes
        self._last_write = now
        if total is None:
            db.execute("UPDATE jobs SET progress=?, message=COALESCE(?, message) WHERE id=?", (done, message, self.id))
        else:
            db.execute("UPDATE jobs SET progress=?, total=?, message=COALESCE(?, message) WHERE id=?",
                       (done, total, message, self.id))


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def submit(kind: str, title: str, fn: Callable[[Job], Any], lock_key: str | None = None) -> str:
    job_id = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO jobs(id, kind, title, status, created_at) VALUES(?,?,?,?,?)",
               (job_id, kind, title, "queued", time.time()))

    def run():
        lock = _lock_for(lock_key) if lock_key else None
        if lock:
            lock.acquire()
        try:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
            result = fn(Job(job_id))
            db.execute("UPDATE jobs SET status='done', finished_at=?, result=?, "
                       "progress=CASE WHEN total>0 THEN total ELSE progress END WHERE id=?",
                       (time.time(), json.dumps(result, default=str), job_id))
        except Exception as e:  # noqa: BLE001
            log.exception("job %s (%s) failed", job_id, title)
            msg = getattr(e, "user_message", None) or f"{type(e).__name__}: {e}"
            db.execute("UPDATE jobs SET status='failed', finished_at=?, message=? WHERE id=?",
                       (time.time(), msg, job_id))
            db.log_activity(f"{title} failed: {msg}", level="error")
        finally:
            if lock:
                lock.release()

    _pool.submit(run)
    return job_id


def get(job_id: str) -> dict | None:
    row = db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
    return _row(row) if row else None


def recent(limit: int = 30) -> list[dict]:
    return [_row(r) for r in db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))]


def _row(r) -> dict:
    d = dict(r)
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    return d


def mark_interrupted() -> None:
    """On startup, jobs left running by a crash or restart are marked failed."""
    db.execute("UPDATE jobs SET status='failed', message='Interrupted by a restart', finished_at=? "
               "WHERE status IN ('queued','running')", (time.time(),))
