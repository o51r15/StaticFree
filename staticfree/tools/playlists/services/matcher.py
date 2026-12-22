"""Matching imported lines to library items.

Order of passes for each line, first confident hit wins:
  1. ids     - plex GUID or IMDb/TMDB/TVDB id
  2. path    - trailing path parts (Artist/Album/file) against the file paths Plex reports,
               so M:\\Music\\... from MediaMonkey finds D:\\Media\\Music\\... without mapping
  3. tags    - artist + title from #EXTINF (or CSV), then from a parsed file name, duration-checked
  4. episode - show + season + episode (show names matched by title, then fuzzy)
  5. fuzzy   - rapidfuzz on "artist title" / "title year", held for review below a threshold
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from .formats import Entry
from .housekeeping import norm

AUTO = 90      # fuzzy score accepted without review
REVIEW = 72    # fuzzy score offered for review


def path_parts(path: str) -> list[str]:
    p = path.replace("\\", "/").lower()
    p = re.sub(r"^[a-z]:/", "", p)
    return [x for x in p.split("/") if x and x != "."]


@dataclass
class Result:
    status: str                 # matched, review, missing
    key: str | None = None
    score: int = 0
    method: str = ""
    candidates: list | None = None

    def to_dict(self) -> dict:
        return {"status": self.status, "key": self.key, "score": self.score, "method": self.method,
                "candidates": self.candidates or []}


class Index:
    """In-memory index of library items (dicts from plexdata.normalize_item)."""

    def __init__(self, items: list[dict]):
        self.items = {it["key"]: it for it in items}
        self.by_file: dict[str, list[str]] = defaultdict(list)
        self.by_tags: dict[tuple, list[str]] = defaultdict(list)
        self.by_id: dict[str, str] = {}
        self.shows: dict[str, list[str]] = defaultdict(list)       # norm show title -> episode keys
        self.episodes: dict[tuple, str] = {}                       # (norm show, s, e) -> key
        self.fuzzy_keys: list[str] = []
        self.fuzzy_text: list[str] = []
        self.fuzzy_squashed: list[str] = []
        for it in items:
            k = it["key"]
            if it.get("file"):
                parts = path_parts(it["file"])
                if parts:
                    self.by_file[parts[-1]].append(k)
            for g in [it.get("guid"), *(it.get("guids") or [])]:
                if g and not g.startswith("local://"):
                    self.by_id[g.lower()] = k
            t = it.get("type")
            if t == "track":
                self.by_tags[(norm(it.get("artist")), norm(it.get("title")))].append(k)
                if it.get("album_artist") and it.get("album_artist") != it.get("artist"):
                    self.by_tags[(norm(it.get("album_artist")), norm(it.get("title")))].append(k)
                self._fuzzy(k, f"{it.get('artist') or ''} {it.get('title') or ''}")
            elif t == "episode":
                s = norm(it.get("show"))
                self.shows[s].append(k)
                self.episodes[(s, it.get("season"), it.get("episode"))] = k
            elif t == "movie":
                self.by_tags[("movie", norm(it.get("title")), it.get("year"))].append(k)
                self.by_tags[("movie", norm(it.get("title")), None)].append(k)
                self._fuzzy(k, f"{it.get('title') or ''} {it.get('year') or ''}")
        self.show_names = list(self.shows)

    def _fuzzy(self, key: str, text: str) -> None:
        self.fuzzy_keys.append(key)
        n = norm(text)
        self.fuzzy_text.append(n)
        self.fuzzy_squashed.append(n.replace(" ", ""))

    # -- passes ------------------------------------------------------------------
    def match(self, e: Entry, show_alias: dict[str, str] | None = None) -> Result:
        for fn in (self._by_ids, self._by_path, self._by_tags, self._by_episode):
            r = fn(e, show_alias or {})
            if r:
                return r
        return self._by_fuzzy(e)

    def _by_ids(self, e: Entry, _a) -> Result | None:
        for scheme, val in (e.ids or {}).items():
            g = val.lower() if scheme == "guid" else f"{scheme}://{val}".lower()
            if g in self.by_id:
                return Result("matched", self.by_id[g], 100, "id")
        return None

    def _by_path(self, e: Entry, _a) -> Result | None:
        if not e.path or "://" in e.path[:10]:
            return None
        parts = path_parts(e.path)
        if not parts:
            return None
        cands = self.by_file.get(parts[-1], [])
        best, best_n = None, 0
        for k in cands:
            theirs = path_parts(self.items[k]["file"])
            n = 0
            while n < min(len(parts), len(theirs)) and parts[-1 - n] == theirs[-1 - n]:
                n += 1
            if n > best_n:
                best, best_n = k, n
            elif n == best_n:
                best = None  # ambiguous at this depth
        if best and (best_n >= 2 or len(cands) == 1):
            return Result("matched", best, 100 if best_n >= 2 else 92, "file")
        return None

    def _pick_by_duration(self, keys: list[str], ms: int | None) -> str | None:
        keys = list(dict.fromkeys(keys))
        if len(keys) == 1 or not ms:
            return keys[0] if keys else None
        best = min(keys, key=lambda k: abs((self.items[k].get("duration") or 0) - ms))
        return best if abs((self.items[best].get("duration") or 0) - ms) <= 5000 else keys[0]

    def _by_tags(self, e: Entry, _a) -> Result | None:
        artist, title = e.artist, e.title
        if e.kind == "movie" or (e.kind == "id" and title):
            keys = self.by_tags.get(("movie", norm(title), e.year)) or \
                (self.by_tags.get(("movie", norm(title), None)) if not e.year else None)
            if keys:
                return Result("matched", keys[0], 98, "title")
            return None
        if not (artist and title) and e.path:
            artist, title = guess_from_path(e.path)
        if not title:
            return None
        if artist:
            keys = self.by_tags.get((norm(artist), norm(title)))
            if keys:
                return Result("matched", self._pick_by_duration(keys, e.duration_ms), 97, "tags")
        return None

    def _by_episode(self, e: Entry, alias: dict[str, str]) -> Result | None:
        if e.kind != "episode" or not e.show:
            return None
        show = alias.get(e.show) or self.resolve_show(e.show)
        if not show:
            return Result("missing", None, 0, "show", [{"show": e.show}])
        k = self.episodes.get((show, e.season, e.episode))
        if k:
            return Result("matched", k, 99, "episode")
        return Result("missing", None, 0, "episode")

    def resolve_show(self, name: str) -> str | None:
        n = norm(name)
        if n in self.shows:
            return n
        if not self.show_names:
            return None
        hit = process.extractOne(n, self.show_names, scorer=fuzz.WRatio)
        return hit[0] if hit and hit[1] >= 90 else None

    def _by_fuzzy(self, e: Entry) -> Result:
        if e.kind == "episode":
            return Result("missing", None, 0, "episode")
        artist, title = e.artist, e.title
        if not title and e.path:
            artist, title = guess_from_path(e.path)
        query = norm(f"{artist or ''} {title or ''} {e.year or ''}")
        if not query or not self.fuzzy_text:
            return Result("missing")
        # Two views: word-based (order/extra words don't matter) and squashed (AC/DC vs ACDC, "thunder struck").
        squashed = query.replace(" ", "")
        pool: dict[int, float] = {}
        # token_sort (not token_set): a short query like "love" must not score 100 against every title containing it
        for _, s, i in process.extract(query, self.fuzzy_text, scorer=fuzz.token_sort_ratio, limit=8):
            pool[i] = max(pool.get(i, 0), s)
        for _, s, i in process.extract(squashed, self.fuzzy_squashed, scorer=fuzz.ratio, limit=8):
            pool[i] = max(pool.get(i, 0), s)
        if not pool:
            return Result("missing")
        ranked = sorted(pool.items(), key=lambda x: -x[1])[:3]
        cands = [{"key": self.fuzzy_keys[i], "score": int(s)} for i, s in ranked]
        i, score = ranked[0]
        key = self.fuzzy_keys[i]
        if e.duration_ms and self.items[key].get("duration") and \
                abs(self.items[key]["duration"] - e.duration_ms) > 15000:
            score -= 15  # same name, clearly different length: probably another version
        if score >= AUTO:
            return Result("matched", key, int(score), "fuzzy", cands)
        if score >= REVIEW:
            return Result("review", key, int(score), "fuzzy", cands)
        return Result("missing", None, int(score), "fuzzy", cands)


_LEADING_NUM = re.compile(r"^\d{1,3}[\s.\-_]+")


def guess_from_path(path: str) -> tuple[str | None, str | None]:
    """Artist/title from a file path: 'Artist - Title.mp3', or Artist/Album/'07 Title.mp3'."""
    parts = path.replace("\\", "/").split("/")
    stem = re.sub(r"\.[a-z0-9]{2,4}$", "", parts[-1], flags=re.I)
    stem = _LEADING_NUM.sub("", stem).strip()
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        a = _LEADING_NUM.sub("", a).strip()
        return a or None, t.strip() or None
    artist = parts[-3] if len(parts) >= 3 else None
    return artist, stem or None
