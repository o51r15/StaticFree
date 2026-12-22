"""Connections to the configured Plex server, as the owner or as any user with access to it.

Plex playlists belong to one user each, so editing someone's playlist means talking to the server
with that user's own server token. The owner's plex.tv account can fetch those tokens for every
Home user and Friend.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import requests
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer

from .. import db
from .plexauth import plex_headers

OWNER = "owner"
_lock = threading.RLock()
_servers: dict[str, tuple[float, PlexServer]] = {}
_users_cache: tuple[float, list[dict]] | None = None
USER_TOKEN_TTL = 1800
USERS_TTL = 300


class NotConfigured(Exception):
    """No server has been chosen yet."""


@dataclass
class ServerConfig:
    url: str
    token: str
    machine_id: str
    name: str


def server_config() -> ServerConfig:
    s = db.get_setting("server")
    if not s:
        raise NotConfigured()
    return ServerConfig(url=s["url"], token=s["token"], machine_id=s["machine_id"], name=s.get("name", "Plex"))


def is_configured() -> bool:
    return bool(db.get_setting("server"))


def _session() -> requests.Session:
    sess = requests.Session()
    sess.headers.update({k: v for k, v in plex_headers().items() if k != "Accept"})
    return sess


def try_connect(url: str, token: str, timeout: float = 8) -> PlexServer:
    return PlexServer(url.rstrip("/"), token, session=_session(), timeout=timeout)


def pick_connection(connections: list[dict], token: str) -> tuple[str, PlexServer]:
    """First connection that answers, in the given order (local, remote, relay)."""
    errors = []
    for c in connections:
        try:
            return c["uri"], try_connect(c["uri"], token, timeout=5)
        except Exception as e:  # noqa: BLE001 - we report all failures together
            errors.append(f"{c['uri']}: {type(e).__name__}")
    raise ConnectionError("Could not reach the server on any address. " + "; ".join(errors))


def owner_server() -> PlexServer:
    return user_server(OWNER)


_admin_acct: tuple[str, MyPlexAccount] | None = None


def admin_account() -> MyPlexAccount:
    """The owner's plex.tv account (cached; rebuilt if the stored token changes)."""
    global _admin_acct
    row = db.query_one("SELECT token FROM accounts WHERE is_admin=1")
    if not row or not row["token"]:
        raise NotConfigured()
    with _lock:
        if _admin_acct and _admin_acct[0] == row["token"]:
            return _admin_acct[1]
    acct = MyPlexAccount(token=row["token"], session=_session())
    with _lock:
        _admin_acct = (row["token"], acct)
    return acct


def user_server(user_id: str) -> PlexServer:
    """A PlexServer acting as the given user ("owner" or a plex.tv user id)."""
    cfg = server_config()
    now = time.time()
    with _lock:
        hit = _servers.get(user_id)
        if hit and (user_id == OWNER or now - hit[0] < USER_TOKEN_TTL):
            return hit[1]
    if user_id == OWNER:
        srv = PlexServer(cfg.url, cfg.token, session=_session(), timeout=60)
    else:
        # plexapi's account.user() can't find Home users by id, so match on id ourselves.
        user = next((u for u in admin_account().users() if str(u.id) == str(user_id)), None)
        if user is None:
            raise PermissionError("That user is no longer on this Plex account.")
        token = user.get_token(cfg.machine_id)
        if not token:
            raise PermissionError("That user no longer has access to this server.")
        srv = PlexServer(cfg.url, token, session=_session(), timeout=60)
    with _lock:
        _servers[user_id] = (now, srv)
    return srv


def list_users(force: bool = False) -> list[dict]:
    """The owner plus every Home user / Friend who can see this server."""
    global _users_cache
    with _lock:
        if not force and _users_cache and time.time() - _users_cache[0] < USERS_TTL:
            return _users_cache[1]
    cfg = server_config()
    acct = admin_account()
    out = [{"id": OWNER, "title": acct.title or acct.username, "thumb": acct.thumb, "kind": "owner"}]
    for u in acct.users():
        if not any(s.machineIdentifier == cfg.machine_id for s in (u.servers or [])) and not u.home:
            continue
        out.append({"id": str(u.id), "title": u.title or u.username, "thumb": u.thumb,
                    "kind": "home" if u.home else "friend", "protected": bool(u.protected)})
    with _lock:
        _users_cache = (time.time(), out)
    return out


def user_title(user_id: str) -> str:
    for u in list_users():
        if u["id"] == user_id:
            return u["title"]
    return user_id


def reset_cache() -> None:
    global _users_cache, _admin_acct
    with _lock:
        _servers.clear()
        _users_cache = None
        _admin_acct = None


def check_home_pin(user_id: str, pin: str | None) -> bool:
    """Ask plex.tv to switch the owner's Home to this user with this PIN, exactly like picking a
    profile in a Plex app. True if Plex accepts it. Managed users have no password, only this."""
    acct = admin_account()
    user = next((u for u in acct.users() if str(u.id) == str(user_id) and u.home), None)
    if user is None:
        return False
    try:
        switched = acct.switchHomeUser(user, pin or None)
    except Exception:  # noqa: BLE001 - plexapi raises Unauthorized/BadRequest for a wrong PIN
        return False
    return bool(switched and switched.authenticationToken)
