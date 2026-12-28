"""Pure helpers for duplicates, splitting, merging and mixing. No Plex access; fully unit-tested.

Plex itself never lets the same item into a playlist twice (checked against a live server), so
"duplicates" here means the same song or video coming from different files: a single and an album
track, a remaster, a second copy in another library, and so on.
"""
from __future__ import annotations

import re
import unicodedata
from itertools import zip_longest

_VERSION_WORDS = (r"remaster(ed)?|\d{4} remaster|deluxe|bonus|explicit|clean|mono|stereo|single version|"
                  r"album version|radio edit|original mix|lp version|digitally remastered")
_PAREN = re.compile(r"[\(\[][^\)\]]*(" + _VERSION_WORDS + r")[^\)\]]*[\)\]]", re.I)
# Longer than any real title. These patterns slow down on very long input (a run of "((((" is scanned from each
# bracket), so norm() never gives them more than this, whatever a request sends.
MAX_TITLE = 300
_DASH = re.compile(r"\s+-\s+.*(" + _VERSION_WORDS + r").*$", re.I)
_FEAT = re.compile(r"[\(\[]?\s*(feat\.?|ft\.?|featuring)\s+[^\)\]]*[\)\]]?", re.I)
_NONWORD = re.compile(r"[^\w]+")


def norm(text: str | None) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", str(text)[:MAX_TITLE])
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = _PAREN.sub(" ", t)
    t = _DASH.sub(" ", t)
    t = _FEAT.sub(" ", t)
    t = t.lower().replace("&", " and ")
    t = _NONWORD.sub(" ", t).strip()
    if t.startswith("the "):
        t = t[4:]
    return re.sub(r"\s+", " ", t)


def identity(item: dict) -> tuple:
    """What makes two playlist items 'the same thing' to a listener."""
    t = item.get("type")
    if t == "episode":
        return ("ep", norm(item.get("show")), item.get("season"), item.get("episode"))
    if t == "movie":
        return ("movie", norm(item.get("title")), item.get("year"))
    return ("track", norm(item.get("artist") or item.get("album_artist")), norm(item.get("title")))


def find_duplicates(items: list[dict], tolerance_ms: int = 3000) -> list[list[int]]:
    """Groups of positions (indexes into items) that look like the same song/video.

    Tracks must also have durations within `tolerance_ms` (a live or extended version is usually
    noticeably longer and is not treated as a duplicate). Items sharing a non-local GUID always match.
    """
    by_guid: dict[str, list[int]] = {}
    by_id: dict[tuple, list[int]] = {}
    for i, it in enumerate(items):
        g = it.get("guid") or ""
        if g and not g.startswith("local://"):
            by_guid.setdefault(g, []).append(i)
        ident = identity(it)
        if ident[1]:
            by_id.setdefault(ident, []).append(i)

    groups: list[set[int]] = [set(v) for v in by_guid.values() if len(v) > 1]
    for ident, idxs in by_id.items():
        if len(idxs) < 2:
            continue
        if ident[0] != "track":
            groups.append(set(idxs))
            continue
        # cluster tracks by duration
        idxs = sorted(idxs, key=lambda i: items[i].get("duration") or 0)
        cluster = [idxs[0]]
        for i in idxs[1:]:
            a = items[cluster[-1]].get("duration") or 0
            b = items[i].get("duration") or 0
            if not a or not b or abs(a - b) <= tolerance_ms:
                cluster.append(i)
            else:
                if len(cluster) > 1:
                    groups.append(set(cluster))
                cluster = [i]
        if len(cluster) > 1:
            groups.append(set(cluster))

    merged: list[set[int]] = []  # merge groups that share members (guid + name matches)
    for g in groups:
        for m in merged:
            if m & g:
                m |= g
                break
        else:
            merged.append(set(g))
    return [sorted(g) for g in sorted(merged, key=min)]


def pick_keeper(items: list[dict], group: list[int], rule: str = "first") -> int:
    if rule == "best":
        return max(group, key=lambda i: (items[i].get("bitrate") or 0, -i))
    return min(group)


def split(items: list[dict], max_ms: int | None = None, max_count: int | None = None) -> list[list[dict]]:
    """Cut a list into consecutive chunks no longer than max_ms and/or max_count."""
    if not max_ms and not max_count:
        raise ValueError("give a duration or a count")
    chunks: list[list[dict]] = [[]]
    total = 0
    for it in items:
        d = it.get("duration") or 0
        cur = chunks[-1]
        if cur and ((max_count and len(cur) >= max_count) or (max_ms and total + d > max_ms)):
            chunks.append([])
            total = 0
        chunks[-1].append(it)
        total += d
    return [c for c in chunks if c]


def merge(lists: list[list[dict]], drop_likely_duplicates: bool = False) -> list[dict]:
    """Concatenate in order, dropping items already present (Plex can't hold an item twice anyway)."""
    seen: set[str] = set()
    out: list[dict] = []
    for lst in lists:
        for it in lst:
            if it["key"] in seen:
                continue
            seen.add(it["key"])
            out.append(it)
    if drop_likely_duplicates:
        drop: set[int] = set()
        for g in find_duplicates(out):
            drop.update(i for i in g if i != min(g))
        out = [it for i, it in enumerate(out) if i not in drop]
    return out


def interleave(shows: list[list[dict]], block: int = 1) -> list[dict]:
    """Round-robin `block` episodes at a time from each show, keeping each show's own order."""
    chunked = [[s[i:i + block] for i in range(0, len(s), block)] for s in shows]
    out: list[dict] = []
    for row in zip_longest(*chunked):
        for chunk in row:
            if chunk:
                out.extend(chunk)
    return out
