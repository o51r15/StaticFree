"""Reading and writing playlist files: m3u/m3u8 in, m3u8/CSV/JSON out, and pasted watch-order lists.
Pure functions only; matching against the library happens in matcher.py.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

# --- reading ----------------------------------------------------------------------


def decode(data: bytes) -> str:
    """m3u8 is UTF-8; old .m3u files from Windows players are often cp1252."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


@dataclass
class Entry:
    line: int
    raw: str
    path: str | None = None
    artist: str | None = None
    title: str | None = None
    duration_ms: int | None = None
    # watch-order fields
    kind: str | None = None          # track, episode, movie, id
    show: str | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None
    ids: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, {}, "")}


_EXTINF = re.compile(r"^#EXTINF:\s*(-?\d+(?:\.\d+)?)?[^,]*,(.*)$", re.I)


def parse_m3u(data: bytes) -> list[Entry]:
    text = decode(data)
    entries: list[Entry] = []
    pending: tuple[int | None, str | None, str | None] | None = None
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            m = _EXTINF.match(line)
            if m:
                secs = float(m.group(1)) if m.group(1) else None
                info = m.group(2).strip()
                artist, title = (info.split(" - ", 1) + [None])[:2] if " - " in info else (None, info or None)
                pending = (int(secs * 1000) if secs and secs > 0 else None, artist, title)
            continue
        e = Entry(line=n, raw=line, path=line, kind="file")
        if pending:
            e.duration_ms, e.artist, e.title = pending
            pending = None
        entries.append(e)
    return entries


# Each finds the episode or year marker and takes the title from what comes before it. A pattern that starts with
# a lazy "^(.+?)" and then a repeated separator backtracks badly on long lines; these look at each position once.
_SXE = re.compile(r"[\s\-:_.]s(?P<s>\d{1,3})\s*e(?P<e>\d{1,4})\b", re.I)       # Show S05E08
_X = re.compile(r"[\s\-:_.](?P<s>\d{1,3})x(?P<e>\d{1,4})\b", re.I)             # Show 5x08
_NUMS = re.compile(r"\s(?P<s>\d{1,3})\s+(?P<e>\d{1,4})$")                       # Show 5 8
_MOVIE_YEAR = re.compile(r"[\(\[](?P<year>(19|20)\d{2})[\)\]]\s*$")             # Movie (2008)
_SEPARATORS = " \t\r\n\f\v-:_."
_IMDB = re.compile(r"\b(tt\d{6,9})\b")
_TAGGED_ID = re.compile(r"\b(tmdb|tvdb)[:\-/](\d+)\b", re.I)


def parse_watchorder(text: str) -> list[Entry]:
    """One item per line. Understands: Show S05E08 · Show 5x08 · Show 5 8 · Movie (2008) ·
    IMDb tt-ids · tmdb:123 / tvdb:123 · or a CSV with a header row."""
    stripped = text.strip()
    first = stripped.splitlines()[0].lower() if stripped else ""
    if ("," in first or "\t" in first) and any(h in first for h in _CSV_HINTS):
        return _parse_csv(stripped)
    out: list[Entry] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip().strip("\t")
        if not line or line.startswith("#"):
            continue
        e = Entry(line=n, raw=line)
        if m := _IMDB.search(line):
            e.kind, e.ids = "id", {"imdb": m.group(1)}
        elif m := _TAGGED_ID.search(line):
            e.kind, e.ids = "id", {m.group(1).lower(): m.group(2)}
        elif ep := _episode(line):
            e.kind, e.show, e.season, e.episode = "episode", *ep
        elif (m := _MOVIE_YEAR.search(line)) and line[:m.start()].strip():
            e.kind, e.title, e.year = "movie", line[:m.start()].strip(), int(m.group("year"))
        else:
            e.kind, e.title = "movie", line
        out.append(e)
    return out


def _episode(line: str) -> tuple[str, int, int] | None:
    """(show, season, episode) from 'Show S05E08', 'Show 5x08' or 'Show 5 8'; the show is what comes before."""
    for rx in (_SXE, _X, _NUMS):
        m = rx.search(line)
        if m and m.start() > 0:
            return line[:m.start()].rstrip(_SEPARATORS).strip(" -:._"), int(m.group("s")), int(m.group("e"))
    return None


_CSV_HINTS = ("title", "show", "imdb", "tmdb", "tvdb", "season", "track", "artist", "song")

# Column names used by Spotify/Apple/YouTube exports (Exportify, TuneMyMusic, Soundiiz,
# Spotlistr, iTunes "Export Playlist" text) mapped onto ours. First match wins.
_CSV_ALIASES = {
    "title": ("title", "track name", "track title", "song name", "song", "track", "name"),
    "artist": ("artist", "artist name(s)", "artist name", "artist names", "artists", "artist(s)",
               "album artist", "album artist name(s)"),
    "duration": ("duration (ms)", "track duration (ms)", "duration_ms"),
    "seconds": ("time", "duration", "length"),
}


def _alias(row: dict) -> dict:
    """Fill our canonical keys from whatever columns the export used."""
    out = dict(row)
    for key, names in _CSV_ALIASES.items():
        if out.get(key):
            continue
        for n in names:
            if row.get(n):
                out[key] = row[n]
                break
    if out.get("artist"):
        # Exportify joins several artists with commas; iTunes uses " & ". The first is the safest match.
        a = out["artist"]
        out["artist"] = a.split(",")[0].strip() if "," in a and "artist name(s)" in row else a
    return out


def _duration_ms(row: dict) -> int | None:
    if (ms := _int(row.get("duration"))) and ms > 0:
        return ms
    v = str(row.get("seconds") or "")
    if re.fullmatch(r"\d+", v):
        return int(v) * 1000
    if m := re.fullmatch(r"(\d+):(\d{1,2})", v):
        return (int(m.group(1)) * 60 + int(m.group(2))) * 1000
    return None


def _parse_csv(text: str) -> list[Entry]:
    out = []
    first = text.splitlines()[0] if text else ""
    delim = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    for n, row in enumerate(reader, 2):
        row = _alias({(k or "").strip().lower(): _uncell((v or "").strip()) for k, v in row.items()})
        e = Entry(line=n, raw=",".join(v for v in row.values() if v)[:300])
        e.duration_ms = _duration_ms(row)
        ids = {k: row[k] for k in ("imdb", "tmdb", "tvdb") if row.get(k)}
        if ids:
            e.kind, e.ids = "id", ids
        if row.get("show") and row.get("season") and row.get("episode"):
            e.kind, e.show = "episode", row["show"]
            e.season, e.episode = _int(row["season"]), _int(row["episode"])
        elif row.get("artist") and row.get("title"):
            e.kind, e.artist, e.title = "track", row["artist"], row["title"]
        elif row.get("title") and not ids:
            e.kind, e.title, e.year = "movie", row["title"], _int(row.get("year"))
        if e.kind:
            out.append(e)
    return out


def _int(v) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def parse_itunes_library(data: bytes) -> list[tuple[str, list[Entry]]]:
    """iTunes / Apple Music "Library.xml" (File > Library > Export Library). Returns
    [(playlist name, entries)] for the user's own playlists; built-in ones (Library, Music,
    Downloaded...) and folders are skipped. Each entry has the file path when there is a
    local file, plus artist/title/duration so matching still works when there isn't."""
    import plistlib
    from urllib.parse import unquote, urlparse
    try:
        lib = plistlib.loads(data)
    except Exception as e:  # noqa: BLE001 - plistlib raises several types
        raise ValueError("That doesn't look like an iTunes/Apple Music library file.") from e
    if not isinstance(lib, dict) or "Tracks" not in lib:
        raise ValueError("That doesn't look like an iTunes/Apple Music library file.")
    tracks = lib.get("Tracks") or {}
    out = []
    for pl in lib.get("Playlists") or []:
        if (pl.get("Master") or pl.get("Distinguished Kind") is not None or pl.get("Folder")
                or pl.get("Visible") is False or not pl.get("Playlist Items")):
            continue
        entries = []
        for n, item in enumerate(pl["Playlist Items"], 1):
            t = tracks.get(str(item.get("Track ID"))) or {}
            if not t:
                continue
            path = None
            loc = t.get("Location") or ""
            if loc.startswith("file://"):
                u = urlparse(loc)
                path = unquote(u.path)
                if re.match(r"^/[A-Za-z]:/", path):      # file://localhost/C:/Music/... on Windows
                    path = path[1:]
                if u.netloc and u.netloc != "localhost":  # file://server/share/... (UNC)
                    path = f"//{u.netloc}{path}"
            artist, title = t.get("Artist") or t.get("Album Artist"), t.get("Name")
            entries.append(Entry(line=n, raw=f"{artist or ''} - {title or ''}".strip(" -") or (path or ""),
                                 path=path, artist=artist, title=title,
                                 duration_ms=_int(t.get("Total Time")), kind="file" if path else "track"))
        if entries:
            out.append((str(pl.get("Name") or "Imported")[:200], entries))
    return out


def looks_like_itunes(data: bytes) -> bool:
    head = data[:600].lower()
    return b"<plist" in head or b"<!doctype plist" in head


# --- writing -----------------------------------------------------------------------


def _line_label(it: dict) -> str:
    if it.get("type") == "track":
        return f"{it.get('artist') or ''} - {it.get('title') or ''}"
    if it.get("type") == "episode":
        return f"{it.get('show')} - S{(it.get('season') or 0):02}E{(it.get('episode') or 0):02} - {it.get('title')}"
    return f"{it.get('title')}" + (f" ({it['year']})" if it.get("year") else "")


def to_m3u8(items: list[dict], path_for) -> str:
    """path_for(item) -> str path to write, or None to skip the item."""
    lines = ["#EXTM3U"]
    for it in items:
        p = path_for(it)
        if not p:
            continue
        secs = round((it.get("duration") or 0) / 1000)
        lines.append(f"#EXTINF:{secs},{_line_label(it)}")
        lines.append(p)
    return "\n".join(lines) + "\n"


CSV_FIELDS = ["position", "type", "title", "artist", "album", "show", "season", "episode", "year", "duration_ms",
              "file", "guid", "imdb", "tmdb", "tvdb"]


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(v):
    """A spreadsheet runs a cell starting with = + - @ as a formula. A leading ' makes it plain text; the
    importer takes it off again (see _uncell)."""
    return "'" + v if isinstance(v, str) and v.startswith(_FORMULA_START) else v


def _uncell(v: str) -> str:
    return v[1:] if v.startswith("'") and v[1:].startswith(_FORMULA_START) else v


def to_csv(items: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    for i, it in enumerate(items, 1):
        ids = external_ids(it)
        row = {"position": i, "type": it.get("type"), "title": it.get("title"), "artist": it.get("artist"),
               "album": it.get("album"), "show": it.get("show"), "season": it.get("season"),
               "episode": it.get("episode"), "year": it.get("year"), "duration_ms": it.get("duration"),
               "file": it.get("file"), "guid": it.get("guid"), **ids}
        w.writerow({k: _cell(v) for k, v in row.items()})
    return buf.getvalue()


def to_json(playlist: dict, items: list[dict]) -> str:
    keep = ("type", "title", "artist", "album", "album_artist", "show", "season", "episode", "year", "duration",
            "file", "guid", "guids", "key")
    return json.dumps({"format": "staticfree-playlist", "version": 1,
                       "playlist": {k: playlist.get(k) for k in ("title", "summary", "type", "smart")},
                       "items": [{k: it.get(k) for k in keep if it.get(k) not in (None, "", [])} for it in items]},
                      indent=2, ensure_ascii=False)


def external_ids(it: dict) -> dict:
    out = {}
    for g in it.get("guids") or []:
        scheme, _, val = g.partition("://")
        if scheme in ("imdb", "tmdb", "tvdb"):
            out[scheme] = val
    return out


def parse_json(data: bytes) -> tuple[dict, list[Entry]]:
    doc = json.loads(decode(data))
    if doc.get("format") != "staticfree-playlist":
        raise ValueError("not a StaticFree playlist file")
    entries = []
    for n, it in enumerate(doc.get("items", []), 1):
        e = Entry(line=n, raw=_line_label(it), path=it.get("file"), artist=it.get("artist"), title=it.get("title"),
                  duration_ms=it.get("duration"), kind=it.get("type"), show=it.get("show"),
                  season=it.get("season"), episode=it.get("episode"), year=it.get("year"))
        e.ids = {**external_ids(it), **({"guid": it["guid"]} if it.get("guid") else {})}
        entries.append(e)
    return doc.get("playlist", {}), entries


def rewrite_path(path: str, find: str, replace: str) -> str:
    """Swap a path prefix, e.g. D:\\Media\\Music -> M:\\Music, keeping the separator style of `replace`."""
    if not find:
        return path
    norm_p, norm_f = path.replace("\\", "/"), find.replace("\\", "/").rstrip("/")
    if not norm_p.lower().startswith(norm_f.lower()):
        return path
    rest = norm_p[len(norm_f):].lstrip("/")
    sep = "\\" if "\\" in replace or (len(replace) >= 2 and replace[1] == ":") else "/"
    return replace.rstrip("/\\") + sep + rest.replace("/", sep)
