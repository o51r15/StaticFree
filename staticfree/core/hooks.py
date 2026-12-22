"""Incoming webhooks (/hooks/<name>), protected by one shared secret.

Tools register a handler; the secret is checked here. Sonarr/Radarr can send the secret as
?key=..., as an X-Api-Key header, or as the password of the webhook's basic auth.
"""
from __future__ import annotations

import hmac
import secrets
from collections.abc import Callable

from .. import db

_handlers: dict[str, Callable[[dict], dict]] = {}


def register(name: str, fn: Callable[[dict], dict]) -> None:
    _handlers[name] = fn


def get(name: str) -> Callable[[dict], dict] | None:
    return _handlers.get(name)


def secret(create: bool = True) -> str:
    s = db.get_setting("hooks.secret") or ""
    if not s and create:
        s = new_secret()
    return s


def new_secret() -> str:
    s = secrets.token_urlsafe(24)
    db.set_setting("hooks.secret", s)
    return s


def check(given: str | None) -> bool:
    s = secret(create=False)
    return bool(s) and bool(given) and hmac.compare_digest(str(given), s)
