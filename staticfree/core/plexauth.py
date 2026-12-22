"""Sign in with Plex (PIN flow) and plex.tv account lookups.

Flow: create a pin -> send the browser to app.plex.tv/auth -> poll the pin until it carries a token.
The user never sees or pastes a token.
"""
from __future__ import annotations

import uuid
from urllib.parse import urlencode

import requests

from .. import APP_NAME, __version__, db

PLEX_TV = "https://plex.tv"
TIMEOUT = 15


def client_id() -> str:
    """A stable id for this install, required by plex.tv."""
    cid = db.get_setting("client_id")
    if not cid:
        cid = f"staticfree-{uuid.uuid4()}"
        db.set_setting("client_id", cid)
    return cid


def plex_headers(token: str | None = None) -> dict[str, str]:
    h = {
        "Accept": "application/json",
        "X-Plex-Product": APP_NAME,
        "X-Plex-Version": __version__,
        "X-Plex-Client-Identifier": client_id(),
        "X-Plex-Device-Name": APP_NAME,
        "X-Plex-Platform": "Web",
    }
    if token:
        h["X-Plex-Token"] = token
    return h


def create_pin() -> dict:
    r = requests.post(f"{PLEX_TV}/api/v2/pins", params={"strong": "true"}, headers=plex_headers(), timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    return {"id": data["id"], "code": data["code"]}


def auth_url(code: str, forward_url: str | None = None) -> str:
    params = {
        "clientID": client_id(),
        "code": code,
        "context[device][product]": APP_NAME,
    }
    if forward_url:
        params["forwardUrl"] = forward_url
    return "https://app.plex.tv/auth#?" + urlencode(params)


def check_pin(pin_id: int) -> str | None:
    """Returns the auth token once the user has approved, else None."""
    r = requests.get(f"{PLEX_TV}/api/v2/pins/{int(pin_id)}", headers=plex_headers(), timeout=TIMEOUT)
    if r.status_code == 404:
        raise PinExpired()
    r.raise_for_status()
    return r.json().get("authToken") or None


class PinExpired(Exception):
    pass


def account_info(token: str) -> dict:
    r = requests.get(f"{PLEX_TV}/api/v2/user", headers=plex_headers(token), timeout=TIMEOUT)
    r.raise_for_status()
    d = r.json()
    return {"id": int(d["id"]), "username": d.get("username") or d.get("title"), "title": d.get("title"),
            "thumb": d.get("thumb"), "email": d.get("email")}


def owned_servers(token: str) -> list[dict]:
    """Plex Media Servers this account owns, with their connections (local first)."""
    r = requests.get(f"{PLEX_TV}/api/v2/resources",
                     params={"includeHttps": 1, "includeRelay": 1, "includeIPv6": 0},
                     headers=plex_headers(token), timeout=TIMEOUT)
    r.raise_for_status()
    servers = []
    for res in r.json():
        if "server" not in (res.get("provides") or "") or not res.get("owned"):
            continue
        conns = []
        for c in res.get("connections") or []:
            conns.append({"uri": c["uri"], "local": bool(c.get("local")), "relay": bool(c.get("relay"))})
            # plex.direct names can be blocked by DNS rebinding protection (common with AdGuard/Pi-hole),
            # so also offer the plain LAN address for local connections.
            if c.get("local") and c.get("address") and not c.get("relay"):
                conns.append({"uri": f"http://{c['address']}:{c.get('port', 32400)}", "local": True, "relay": False})
        seen, ordered = set(), []
        for c in sorted(conns, key=lambda c: (c["relay"], not c["local"], not c["uri"].startswith("https"))):
            if c["uri"] not in seen:
                seen.add(c["uri"])
                ordered.append(c)
        servers.append({
            "name": res.get("name"),
            "machine_id": res.get("clientIdentifier"),
            "token": res.get("accessToken") or token,
            "version": res.get("productVersion"),
            "connections": ordered,
        })
    return servers
