"""Reading playlists and library items from Plex as plain dicts the UI can use.

Raw JSON calls are used instead of plexapi objects for lists: they are several times faster for
thousands of items and give us exactly the fields we need.
"""
from __future__ import annotations

from typing import Any

from plexapi.server import PlexServer

from ....core import plex

PAGE = 1000
MEDIA_TYPES = {"audio": "music", "video": "video", "photo": "photo"}


class PlaylistError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.user_message = message


def server(user_id: str) -> PlexServer:
    return plex.user_server(user_id)


def get_json(srv: PlexServer, path: str, params: dict | None = None, timeout: int = 60) -> dict:
    params = dict(params or {})
    r = srv._session.get(srv.url(path), params=params, timeout=timeout,
                         headers={"Accept": "application/json", "X-Plex-Token": srv._token})
    if r.status_code == 404:
        raise PlaylistError("That item no longer exists on the server.")
    if r.status_code >= 500:
        raise PlaylistError(f"Plex couldn't load this (server error {r.status_code}).")
    r.raise_for_status()
    return r.json().get("MediaContainer", {}) if r.content else {}


# --- playlists -----------------------------------------------------------------

def _playlist_summary(m: dict) -> dict:
    return {
        "key": str(m["ratingKey"]),
        "title": m.get("title", ""),
        "type": MEDIA_TYPES.get(m.get("playlistType"), m.get("playlistType")),
        "smart": bool(m.get("smart")),
        "count": int(m.get("leafCount") or 0),
        "duration": int(m.get("duration") or 0),
        "updated": int(m.get("updatedAt") or 0),
        "added": int(m.get("addedAt") or 0),
        "summary": m.get("summary") or "",
        "thumb": m.get("thumb") or m.get("composite"),
        "content": m.get("content"),
        "readonly": bool(m.get("readOnly")),
    }


def list_playlists(user_id: str) -> list[dict]:
    srv = server(user_id)
    mc = get_json(srv, "/playlists")
    return [_playlist_summary(m) for m in mc.get("Metadata", [])]


def get_playlist(user_id: str, key: str) -> dict:
    srv = server(user_id)
    mc = get_json(srv, f"/playlists/{int(key)}")
    items = mc.get("Metadata") or []
    if not items:
        raise PlaylistError("That playlist no longer exists.")
    return _playlist_summary(items[0])


def playlist_items(user_id: str, key: str) -> list[dict]:
    srv = server(user_id)
    out: list[dict] = []
    start = 0
    while True:
        try:
            mc = get_json(srv, f"/playlists/{int(key)}/items",
                          {"X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE, "includeGuids": 1})
        except PlaylistError as e:
            if "server error" in e.user_message:
                raise PlaylistError("Plex can't load this playlist. If it's a smart playlist, the library it "
                                    "was built from may have been removed or recreated.") from e
            raise
        batch = mc.get("Metadata", [])
        out.extend(normalize_item(m) for m in batch)
        total = int(mc.get("totalSize") or len(out))
        start += len(batch)
        if not batch or start >= total:
            break
    return out


def normalize_item(m: dict) -> dict[str, Any]:
    """One playlist or library item, flattened for the table."""
    t = m.get("type")
    media = (m.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    d = {
        "pid": m.get("playlistItemID"),
        "key": str(m.get("ratingKey", "")),
        "type": t,
        "title": m.get("title", ""),
        "year": m.get("year") or m.get("parentYear"),
        "duration": int(m.get("duration") or 0),
        "rating": m.get("userRating"),
        "plays": int(m.get("viewCount") or 0),
        "watched": bool(m.get("viewCount")),
        "offset": int(m.get("viewOffset") or 0),
        "last_played": int(m.get("lastViewedAt") or 0),
        "added": int(m.get("addedAt") or 0),
        "thumb": m.get("thumb") or m.get("parentThumb") or m.get("grandparentThumb"),
        "guid": m.get("guid"),
        "guids": [g["id"] for g in m.get("Guid", []) if "id" in g],
        "file": part.get("file"),
        "bitrate": media.get("bitrate"),
        "codec": media.get("audioCodec") if t == "track" else media.get("videoCodec"),
        "resolution": media.get("videoResolution"),
        "section": str(m.get("librarySectionID") or ""),
    }
    if t == "track":
        d["artist"] = m.get("originalTitle") or m.get("grandparentTitle", "")
        d["album_artist"] = m.get("grandparentTitle", "")
        d["album"] = m.get("parentTitle", "")
        d["track"] = m.get("index")
        d["disc"] = m.get("parentIndex")
    elif t == "episode":
        d["show"] = m.get("grandparentTitle", "")
        d["season"] = m.get("parentIndex")
        d["episode"] = m.get("index")
        d["aired"] = m.get("originallyAvailableAt")
    elif t == "movie":
        d["aired"] = m.get("originallyAvailableAt")
    return d


# --- library browsing --------------------------------------------------------------

SECTION_KIND = {"artist": "music", "movie": "movie", "show": "show", "photo": "photo"}


def sections(user_id: str) -> list[dict]:
    srv = server(user_id)
    mc = get_json(srv, "/library/sections")
    return [{"key": s["key"], "title": s["title"], "kind": SECTION_KIND.get(s["type"], s["type"])}
            for s in mc.get("Directory", []) if s.get("type") in SECTION_KIND]


def search(user_id: str, query: str, section_key: str | None = None, limit: int = 30) -> list[dict]:
    """Search across the library. Returns artists/albums/tracks/shows/seasons/episodes/movies."""
    srv = server(user_id)
    params = {"query": query, "limit": limit, "includeCollections": 0, "includeExternalMedia": 0}
    if section_key:
        params["sectionId"] = int(section_key)
    mc = get_json(srv, "/hubs/search", params)
    out = []
    for hub in mc.get("Hub", []):
        if hub.get("type") not in ("artist", "album", "track", "show", "season", "episode", "movie"):
            continue
        for m in hub.get("Metadata", []):
            # sectionId narrows ranking but Plex still returns other libraries' hits; filter here.
            if section_key and str(m.get("librarySectionID", section_key)) != str(section_key):
                continue
            out.append(browse_entry(m))
    return out


def children(user_id: str, key: str) -> list[dict]:
    srv = server(user_id)
    mc = get_json(srv, f"/library/metadata/{int(key)}/children")
    return [browse_entry(m) for m in mc.get("Metadata", [])]


def section_items(user_id: str, section_key: str, start: int = 0, size: int = 100, sort: str = "titleSort") -> dict:
    srv = server(user_id)
    mc = get_json(srv, f"/library/sections/{int(section_key)}/all",
                  {"X-Plex-Container-Start": int(start), "X-Plex-Container-Size": int(size), "sort": sort})
    return {"total": int(mc.get("totalSize") or 0),
            "items": [browse_entry(m) for m in mc.get("Metadata", [])]}


def browse_entry(m: dict) -> dict:
    t = m.get("type")
    sub = {
        "artist": "Artist", "album": m.get("parentTitle", ""), "track": " · ".join(
            x for x in (m.get("originalTitle") or m.get("grandparentTitle"), m.get("parentTitle")) if x),
        "show": "Show", "season": m.get("parentTitle", ""),
        "episode": f"{m.get('grandparentTitle', '')} · S{m.get('parentIndex', 0):02}E{m.get('index', 0):02}"
        if isinstance(m.get("parentIndex"), int) and isinstance(m.get("index"), int) else m.get("grandparentTitle", ""),
        "movie": str(m.get("year") or ""),
    }.get(t, "")
    return {
        "key": str(m.get("ratingKey")),
        "type": t,
        "title": m.get("title", ""),
        "sub": sub,
        "thumb": m.get("thumb") or m.get("parentThumb") or m.get("grandparentThumb"),
        "leaf": t in ("track", "episode", "movie"),
        "count": m.get("leafCount") or m.get("childCount"),
        "duration": int(m.get("duration") or 0),
    }


def thumb_bytes(user_id: str, path: str, width: int = 120) -> tuple[bytes, str]:
    """A small thumbnail through Plex's photo transcoder, so the browser never needs a token."""
    if not path.startswith(("/library/", "/playlists/")):
        raise PlaylistError("bad image path")
    srv = server(user_id)
    r = srv._session.get(srv.url("/photo/:/transcode"), timeout=30,
                         params={"width": width, "height": width, "minSize": 1, "upscale": 1, "url": path},
                         headers={"X-Plex-Token": srv._token})
    r.raise_for_status()
    return r.content, r.headers.get("Content-Type", "image/jpeg")
