"""Suggestions for a playlist (Spotify's "Recommended songs", Plexamp's sonic features).

Music: tracks that sound like the playlist, using the server's sonic analysis (Plex Pass feature;
without it there are simply no suggestions). TV: the next episodes of shows already in the playlist.
Movies: Plex's "similar" list. Anything already in the playlist is never suggested.
"""
from __future__ import annotations

from collections import defaultdict

from .plexdata import PlaylistError, browse_entry, get_json, playlist_items, server

SEEDS = 12


def _spread(items: list, n: int) -> list:
    if len(items) <= n:
        return items
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def for_playlist(user_id: str, key: str, limit: int = 30) -> dict:
    items = playlist_items(user_id, key)
    if not items:
        return {"items": [], "note": "Add a few items first, then suggestions appear here."}
    have = {it["key"] for it in items}
    kinds = {it["type"] for it in items}
    srv = server(user_id)
    score: dict[str, float] = defaultdict(float)
    meta: dict[str, dict] = {}
    note = ""
    if "track" in kinds:
        seeds = _spread([it for it in items if it["type"] == "track"], SEEDS)
        for s in seeds:
            try:
                mc = get_json(srv, f"/library/metadata/{int(s['key'])}/nearest", {"limit": 20, "maxDistance": 0.3})
            except PlaylistError:
                continue
            for rank, m in enumerate(mc.get("Metadata", [])):
                k = str(m.get("ratingKey"))
                if k in have:
                    continue
                score[k] += 1.0 / (rank + 2)
                meta[k] = m
        if not score:
            note = "No sound-alike tracks found. This needs Sonic Analysis turned on for the music library in Plex."
    if "episode" in kinds:
        shows: dict[str, dict] = {}
        for it in items:
            if it["type"] == "episode" and it.get("show"):
                shows.setdefault(it["show"], it)
        for it in list(shows.values())[:15]:
            try:
                ep = get_json(srv, f"/library/metadata/{int(it['key'])}")["Metadata"][0]
                leaves = get_json(srv, f"/library/metadata/{int(ep['grandparentRatingKey'])}/allLeaves").get("Metadata", [])
            except (PlaylistError, KeyError, IndexError, ValueError):
                continue
            nxt = [m for m in leaves if str(m.get("ratingKey")) not in have]
            last_in = max((n for n, m in enumerate(leaves) if str(m.get("ratingKey")) in have), default=-1)
            after = [m for m in leaves[last_in + 1:] if str(m.get("ratingKey")) not in have] or nxt
            for rank, m in enumerate(after[:5]):
                k = str(m["ratingKey"])
                score[k] += 1.0 / (rank + 1)
                meta[k] = m
    if "movie" in kinds:
        for s in _spread([it for it in items if it["type"] == "movie"], SEEDS):
            try:
                mc = get_json(srv, f"/library/metadata/{int(s['key'])}/similar", {"count": 12})
            except PlaylistError:
                continue
            for rank, m in enumerate(mc.get("Metadata", [])):
                k = str(m.get("ratingKey"))
                if k and k not in have:
                    score[k] += 1.0 / (rank + 2)
                    meta[k] = m
    ranked = sorted(score, key=lambda k: -score[k])[:limit]
    out = [browse_entry(meta[k]) for k in ranked]
    if not out and not note:
        note = "No suggestions for this playlist yet."
    return {"items": out, "note": note}
