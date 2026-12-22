"""Smart playlists people can actually build: rules (match all / any), a limit, an order.

Modelled on the rule dialogs in Apple Music, MusicBee and foobar2000. Plex does the matching:
the rules become Plex's own advanced filters, so a *live* playlist keeps itself current inside Plex,
and a *one-time* playlist is the current result saved as a regular, editable playlist.
"""
from __future__ import annotations

import json
import time

from .... import db
from . import edit
from .plexdata import PlaylistError, get_json, normalize_item, server

# kind -> (Plex libtype, section type)
KINDS = {"music": ("track", "artist"), "movie": ("movie", "movie"), "episode": ("episode", "show")}

# Rule fields shown to people, per kind: id -> (label, plex field, value type)
FIELDS: dict[str, dict[str, tuple[str, str, str]]] = {
    "music": {
        "artist": ("Artist", "artist.title", "string"),
        "album": ("Album", "album.title", "string"),
        "title": ("Song title", "track.title", "string"),
        "genre": ("Genre", "album.genre", "tag"),
        "style": ("Style", "album.style", "tag"),
        "mood": ("Mood", "track.mood", "tag"),
        "year": ("Year", "album.year", "integer"),
        "decade": ("Decade", "album.decade", "decade"),
        "rating": ("My rating (stars)", "track.userRating", "stars"),
        "plays": ("Plays", "track.viewCount", "integer"),
        "skips": ("Skips", "track.skipCount", "integer"),
        "played": ("Last played", "track.lastViewedAt", "date"),
        "added": ("Date added", "track.addedAt", "date"),
        "collection": ("Collection", "album.collection", "tag"),
    },
    "movie": {
        "title": ("Title", "movie.title", "string"),
        "genre": ("Genre", "movie.genre", "tag"),
        "year": ("Year", "movie.year", "integer"),
        "decade": ("Decade", "movie.decade", "decade"),
        "collection": ("Collection", "movie.collection", "tag"),
        "director": ("Director", "movie.director", "tag"),
        "actor": ("Actor", "movie.actor", "tag"),
        "studio": ("Studio", "movie.studio", "string"),
        "rating": ("My rating (stars)", "movie.userRating", "stars"),
        "unwatched": ("Unwatched", "movie.unwatched", "boolean"),
        "plays": ("Plays", "movie.viewCount", "integer"),
        "played": ("Last watched", "movie.lastViewedAt", "date"),
        "added": ("Date added", "movie.addedAt", "date"),
        "released": ("Release date", "movie.originallyAvailableAt", "date"),
    },
    "episode": {
        "show": ("Show", "show.title", "string"),
        "showgenre": ("Show genre", "show.genre", "tag"),
        "season": ("Season", "season.index", "integer"),
        "title": ("Episode title", "episode.title", "string"),
        "year": ("Year", "episode.year", "integer"),
        "unwatched": ("Unwatched", "episode.unwatched", "boolean"),
        "plays": ("Plays", "episode.viewCount", "integer"),
        "played": ("Last watched", "episode.lastViewedAt", "date"),
        "added": ("Date added", "episode.addedAt", "date"),
        "aired": ("Air date", "episode.originallyAvailableAt", "date"),
        "rating": ("My rating (stars)", "episode.userRating", "stars"),
    },
}

# value type -> operator id -> (label, plexapi key suffix)
OPERATORS: dict[str, dict[str, tuple[str, str]]] = {
    "string": {"contains": ("contains", ""), "not_contains": ("doesn't contain", "!"), "is": ("is", "=="),
               "is_not": ("is not", "!=="), "starts": ("starts with", "<"), "ends": ("ends with", ">")},
    "tag": {"is": ("is", ""), "is_not": ("is not", "!")},
    "integer": {"is": ("is", ""), "is_not": ("is not", "!"), "gt": ("is more than", ">>"), "lt": ("is less than", "<<")},
    "stars": {"is": ("is", ""), "gt": ("is more than", ">>"), "lt": ("is less than", "<<")},
    "decade": {"is": ("is", "")},                 # Plex ignores other comparisons on decades (tested)
    "date": {"within": ("is in the last", ">>"), "not_within": ("is not in the last", "<<")},
    "boolean": {"is": ("is", "")},
}

# order id -> (label, plex sort per kind or None for all kinds)
ORDERS: dict[str, tuple[str, dict[str, str]]] = {
    "random": ("Random", {"music": "random", "movie": "random", "episode": "random"}),
    "most_played": ("Most played", {"music": "viewCount:desc", "movie": "viewCount:desc", "episode": "viewCount:desc"}),
    "least_played": ("Least played", {"music": "viewCount", "movie": "viewCount", "episode": "viewCount"}),
    "recent_added": ("Recently added", {"music": "addedAt:desc", "movie": "addedAt:desc", "episode": "addedAt:desc"}),
    "recent_played": ("Recently played", {"music": "lastViewedAt:desc", "movie": "lastViewedAt:desc",
                                          "episode": "lastViewedAt:desc"}),
    "least_recent": ("Not played for the longest", {"music": "lastViewedAt", "movie": "lastViewedAt",
                                                    "episode": "lastViewedAt"}),
    "top_rated": ("Highest rated", {"music": "userRating:desc", "movie": "userRating:desc", "episode": "userRating:desc"}),
    "oldest": ("Oldest first", {"movie": "originallyAvailableAt", "episode": "originallyAvailableAt"}),
    "newest": ("Newest first", {"movie": "originallyAvailableAt:desc", "episode": "originallyAvailableAt:desc"}),
    "title": ("Title (A–Z)", {"music": "titleSort", "movie": "titleSort", "episode": "titleSort"}),
}

DATE_UNITS = {"days": "d", "weeks": "w", "months": "mon", "years": "y"}


def catalog() -> dict:
    """Everything the rule builder needs to draw itself."""
    return {
        "kinds": {"music": "Music", "movie": "Movies", "episode": "TV episodes"},
        "fields": {k: [{"id": fid, "label": f[0], "type": f[2]} for fid, f in fs.items()] for k, fs in FIELDS.items()},
        "operators": {t: [{"id": oid, "label": o[0]} for oid, o in ops.items()] for t, ops in OPERATORS.items()},
        "orders": {k: [{"id": oid, "label": o[0]} for oid, o in ORDERS.items() if k in o[1]] for k in KINDS},
        "date_units": list(DATE_UNITS),
    }


def _rule_filter(kind: str, rule: dict) -> dict:
    fid, oid, value = rule.get("field"), rule.get("op"), rule.get("value")
    if fid not in FIELDS[kind]:
        raise PlaylistError("Pick what each rule looks at.")
    label, plex_field, vtype = FIELDS[kind][fid]
    if oid not in OPERATORS[vtype]:
        raise PlaylistError(f"Pick how to compare {label.lower()}.")
    suffix = OPERATORS[vtype][oid][1]
    if vtype == "date":
        try:
            n = int(rule.get("amount") or value)
        except (TypeError, ValueError):
            raise PlaylistError(f"{label}: enter a number of {rule.get('unit') or 'days'}.") from None
        value = f"{max(1, n)}{DATE_UNITS.get(rule.get('unit') or 'days', 'd')}"
    elif vtype == "boolean":
        value = 1 if value in (True, 1, "1", "true", "yes") else 0
    elif vtype in ("integer", "stars", "decade"):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise PlaylistError(f"{label}: enter a number.") from None
        if vtype == "stars":
            value = max(0, min(5, value)) * 2      # Plex stores ratings out of 10
    else:
        value = str(value or "").strip()
        if not value:
            raise PlaylistError(f"{label}: enter something to match.")
    return {plex_field + suffix: value}


def build_filters(kind: str, spec: dict) -> dict | None:
    rules = [r for r in spec.get("rules") or [] if r.get("field")]
    if not rules:
        return None
    parts = [_rule_filter(kind, r) for r in rules]
    if len(parts) == 1:
        return parts[0]
    return {"or" if spec.get("match") == "any" else "and": parts}


def _section(user_id: str, section_key: str, kind: str):
    sec = server(user_id).library.sectionByID(int(section_key))
    if sec.type != KINDS[kind][1]:
        raise PlaylistError("That library doesn't hold that kind of item.")
    return sec


def _sort(kind: str, spec: dict) -> str | None:
    order = ORDERS.get(spec.get("order") or "")
    return order[1].get(kind) if order else None


def _limit(spec: dict) -> int | None:
    try:
        n = int(spec.get("limit") or 0)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _search_key(sec, kind: str, spec: dict) -> str:
    key = sec._buildSearchKey(sort=_sort(kind, spec), libtype=KINDS[kind][0], filters=build_filters(kind, spec))
    return key


def preview(user_id: str, spec: dict, size: int = 50) -> dict:
    kind = spec.get("kind")
    if kind not in KINDS:
        raise PlaylistError("Pick music, movies or TV episodes.")
    sec = _section(user_id, spec.get("section"), kind)
    try:
        key = _search_key(sec, kind, spec)
    except PlaylistError:
        raise
    except Exception as e:  # noqa: BLE001 - plexapi says which value it didn't know
        raise PlaylistError(f"Plex didn't accept those rules: {e}") from e
    srv = server(user_id)
    total = int(get_json(srv, key, {"X-Plex-Container-Start": 0, "X-Plex-Container-Size": 0}).get("totalSize") or 0)
    limit = _limit(spec)
    shown = min(size, limit or size)
    mc = get_json(srv, key, {"X-Plex-Container-Start": 0, "X-Plex-Container-Size": shown})
    items = [normalize_item(m) for m in mc.get("Metadata", [])]
    count = min(total, limit) if limit else total
    return {"total": total, "count": count, "items": items,
            "duration": sum(i["duration"] for i in items) * (count / len(items)) if items else 0}


def _all_keys(user_id: str, spec: dict) -> list[str]:
    kind = spec["kind"]
    sec = _section(user_id, spec.get("section"), kind)
    key, srv, limit = _search_key(sec, kind, spec), server(user_id), _limit(spec)
    out: list[str] = []
    while True:
        want = 1000 if not limit else min(1000, limit - len(out))
        mc = get_json(srv, key, {"X-Plex-Container-Start": len(out), "X-Plex-Container-Size": want})
        batch = [str(m["ratingKey"]) for m in mc.get("Metadata", [])]
        out += batch
        if not batch or len(batch) < want or (limit and len(out) >= limit):
            return out[:limit] if limit else out


def create(user_id: str, title: str, spec: dict, live: bool, actor: str | None = None) -> dict:
    title = (title or "").strip() or "Smart playlist"
    kind = spec.get("kind")
    if kind not in KINDS:
        raise PlaylistError("Pick music, movies or TV episodes.")
    if live:
        sec = _section(user_id, spec.get("section"), kind)
        try:
            pl = server(user_id).createPlaylist(title, section=sec, smart=True, libtype=KINDS[kind][0],
                                                filters=build_filters(kind, spec), sort=_sort(kind, spec),
                                                limit=_limit(spec))
        except PlaylistError:
            raise
        except Exception as e:  # noqa: BLE001
            raise PlaylistError(f"Plex didn't accept those rules: {e}") from e
        key = str(pl.ratingKey)
    else:
        keys = _all_keys(user_id, spec)
        if not keys:
            raise PlaylistError("Nothing matches those rules yet, so there's nothing to save.")
        key = edit.create(user_id, title, keys, actor=actor)["key"]
    save_rules(user_id, key, spec, live)
    db.log_activity(f"Created {'smart' if live else 'one-time'} playlist \"{title}\" from rules", actor=actor)
    return {"key": key}


def update(user_id: str, key: str, spec: dict, actor: str | None = None) -> dict:
    """New rules for a playlist made here. Live: Plex re-filters. One-time: refilled with the new result."""
    row = rules_for(user_id, key)
    if row is None:
        raise PlaylistError("This playlist's rules weren't made in StaticFree, so they can't be edited here.")
    spec = {**spec, "kind": row["spec"]["kind"], "section": row["spec"]["section"]}
    if row["live"]:
        try:
            srv = server(user_id)
            pl = srv.fetchItem(int(key))
            pl.updateFilters(limit=_limit(spec), sort=_sort(spec["kind"], spec), filters=build_filters(spec["kind"], spec))
        except PlaylistError:
            raise
        except Exception as e:  # noqa: BLE001
            raise PlaylistError(f"Plex didn't accept those rules: {e}") from e
    else:
        keys = _all_keys(user_id, spec)
        if not keys:
            raise PlaylistError("Nothing matches those rules, so the playlist was left as it was.")
        edit.sync_to(user_id, key, keys, "Before refilling from rules", actor=actor)
    save_rules(user_id, key, spec, row["live"])
    db.log_activity("Changed playlist rules", actor=actor)
    return {"key": key}


def save_rules(user_id: str, key: str, spec: dict, live: bool) -> None:
    db.execute("INSERT INTO smart_rules(user, pl_key, spec, live, updated) VALUES(?,?,?,?,?) "
               "ON CONFLICT(user, pl_key) DO UPDATE SET spec=excluded.spec, live=excluded.live, updated=excluded.updated",
               (user_id, str(key), json.dumps(spec), 1 if live else 0, time.time()))


def rules_for(user_id: str, key: str) -> dict | None:
    row = db.query_one("SELECT * FROM smart_rules WHERE user=? AND pl_key=?", (user_id, str(key)))
    return {"spec": json.loads(row["spec"]), "live": bool(row["live"])} if row else None


def choices(user_id: str, section_key: str, kind: str, field_id: str) -> list[str]:
    """Values for a tag rule (genres, moods, collections…), as shown in Plex."""
    if field_id not in FIELDS.get(kind, {}) or FIELDS[kind][field_id][2] != "tag":
        return []
    sec = _section(user_id, section_key, kind)
    plex_field = FIELDS[kind][field_id][1]
    libtype, name = plex_field.split(".", 1)
    try:
        return sorted({c.title for c in sec.listFilterChoices(name, libtype=libtype)}, key=str.lower)
    except Exception:  # noqa: BLE001 - some fields have no list (e.g. a huge actor list); free text then
        return []


