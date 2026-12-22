"""Recurring background work (sync, progress, repair). Tools register their periodic tasks here."""
from __future__ import annotations

import logging
from collections.abc import Callable

from apscheduler.schedulers.background import BackgroundScheduler

log = logging.getLogger("staticfree.scheduler")
_scheduler = BackgroundScheduler(daemon=True, job_defaults={"coalesce": True, "max_instances": 1})
_tasks: list[tuple[str, Callable[[], None], int]] = []


def register(task_id: str, fn: Callable[[], None], minutes: int) -> None:
    """Run fn every `minutes`. Safe to call before start(); registering an id again replaces it."""
    _tasks[:] = [t for t in _tasks if t[0] != task_id]
    _tasks.append((task_id, fn, minutes))
    if _scheduler.running:
        _add(task_id, fn, minutes)


def _add(task_id: str, fn: Callable[[], None], minutes: int) -> None:
    def safe():
        try:
            fn()
        except Exception:  # noqa: BLE001
            log.exception("scheduled task %s failed", task_id)
    _scheduler.add_job(safe, "interval", minutes=minutes, id=task_id, replace_existing=True)


def reschedule(task_id: str, minutes: int) -> None:
    """Change how often a registered task runs."""
    for i, (tid, fn, _) in enumerate(_tasks):
        if tid == task_id:
            _tasks[i] = (tid, fn, minutes)
            if _scheduler.running:
                _add(tid, fn, minutes)


def run_soon(task_id: str, seconds: int = 0) -> bool:
    """Run a registered task once, `seconds` from now. Repeated calls before it runs just move it
    (so a burst of webhook calls becomes one run)."""
    from datetime import datetime, timedelta
    for tid, fn, _ in _tasks:
        if tid == task_id and _scheduler.running:
            def safe(fn=fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    log.exception("task %s failed", task_id)
            _scheduler.add_job(safe, "date", run_date=datetime.now() + timedelta(seconds=seconds),
                               id=task_id + ".once", replace_existing=True)
            return True
    return False


def start() -> None:
    if _scheduler.running:
        return
    for t in _tasks:
        _add(*t)
    _scheduler.start()


def shutdown() -> None:
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
