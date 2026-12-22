from staticfree.tools.playlists.services.formats import (
    parse_json,
    parse_m3u,
    parse_watchorder,
    rewrite_path,
    to_csv,
    to_json,
    to_m3u8,
)
from staticfree.tools.playlists.services.matcher import Index, guess_from_path

LIB = [
    {"key": "1", "type": "track", "artist": "ABBA", "title": "Waterloo", "duration": 168000,
     "file": r"D:\Media\Music\ABBA\Waterloo (1974)\01 Waterloo.mp3", "guid": "plex://track/a"},
    {"key": "2", "type": "track", "artist": "ABBA", "title": "Waterloo", "duration": 170000,
     "file": r"D:\Media\Music\ABBA\Gold (1992)\05 Waterloo.mp3", "guid": "plex://track/b"},
    {"key": "3", "type": "track", "artist": "AC/DC", "title": "Thunderstruck", "duration": 292000,
     "file": r"D:\Media\Music\AC_DC\The Razors Edge\01 Thunderstruck.flac", "guid": "local://9"},
    {"key": "4", "type": "episode", "show": "Star Trek: Deep Space Nine", "season": 5, "episode": 8, "title": "x"},
    {"key": "5", "type": "movie", "title": "Iron Man", "year": 2008, "guids": ["imdb://tt0371746"]},
    {"key": "6", "type": "track", "artist": "01 Nada", "title": "01", "duration": 1, "file": "/x/y/01.mp3"},
    {"key": "7", "type": "track", "artist": "The Beatles", "title": "All You Need Is Love", "duration": 230000},
]
IDX = Index(LIB)


def test_parse_m3u_extinf_paths_and_encodings():
    data = ("#EXTM3U\n#EXTINF:168,ABBA - Waterloo\nM:\\Music\\ABBA\\Waterloo (1974)\\01 Waterloo.mp3\n\n"
            "# comment\nC:/other/Thunderstruck.flac\n").encode("cp1252")
    es = parse_m3u(b"\xef\xbb\xbf" + data)
    assert len(es) == 2 and es[0].artist == "ABBA" and es[0].title == "Waterloo" and es[0].duration_ms == 168000
    assert es[1].artist is None and es[1].path == "C:/other/Thunderstruck.flac"
    assert parse_m3u("#EXTINF:-1,Café\nx.mp3".encode("cp1252"))[0].title == "Café"


def test_match_by_path_suffix_without_mapping():
    e = parse_m3u(b"M:\\Music\\ABBA\\Waterloo (1974)\\01 Waterloo.mp3")[0]
    r = IDX.match(e)
    assert r.status == "matched" and r.key == "1" and r.method == "file"


def test_match_by_tags_uses_duration():
    e = parse_m3u(b"#EXTINF:170,ABBA - Waterloo\n/nowhere/z.mp3")[0]
    r = IDX.match(e)
    assert r.key == "2" and r.method == "tags"


def test_match_from_filename_and_fuzzy():
    assert IDX.match(parse_m3u(b"D:/dl/AC-DC - Thunderstruck.mp3")[0]).key == "3"
    r = IDX.match(parse_m3u(b"#EXTINF:290,ACDC - Thunder struck (live)\nhttp://x")[0])
    assert r.status in ("matched", "review") and r.key == "3"
    assert IDX.match(parse_m3u(b"#EXTINF:100,Nobody - Nothing Like This\nq.mp3")[0]).status == "missing"
    assert IDX.match(parse_m3u(b"#EXTINF:100,Love\nq.mp3")[0]).status == "missing"  # short titles don't fuzzy-match


def test_watchorder_lines():
    es = parse_watchorder("Star Trek: Deep Space Nine S05E08\nDS9 5 8\nIron Man (2008)\ntt0371746\n# skip\ntmdb:42")
    assert [e.kind for e in es] == ["episode", "episode", "movie", "id", "id"]
    assert (es[1].show, es[1].season, es[1].episode) == ("DS9", 5, 8)
    assert IDX.match(es[0]).key == "4"
    assert IDX.match(es[1]).status == "missing"                       # unknown abbreviation...
    assert IDX.match(es[1], {"DS9": "star trek deep space nine"}).key == "4"   # ...until the user maps it
    assert IDX.match(es[2]).key == "5" and IDX.match(es[3]).key == "5"


def test_watchorder_csv():
    es = parse_watchorder("show,season,episode\nStar Trek: Deep Space Nine,5,8\n")
    assert es[0].kind == "episode" and IDX.match(es[0]).key == "4"


def test_guess_from_path():
    assert guess_from_path(r"M:\Music\ABBA\Gold\05 Waterloo.mp3") == ("ABBA", "Waterloo")
    assert guess_from_path("07 - Queen - Bohemian Rhapsody.flac") == ("Queen", "Bohemian Rhapsody")


def test_exports_roundtrip():
    items = [LIB[0], LIB[3], LIB[4]]
    m3u = to_m3u8(items, lambda it: it.get("file"))
    assert m3u.startswith("#EXTM3U") and "#EXTINF:168,ABBA - Waterloo" in m3u and m3u.count("#EXTINF") == 1
    csv_text = to_csv(items)
    assert "imdb" in csv_text.splitlines()[0] and "tt0371746" in csv_text
    meta, entries = parse_json(to_json({"title": "T"}, items).encode())
    assert meta["title"] == "T" and [IDX.match(e).key for e in entries] == ["1", "4", "5"]


def test_rewrite_path():
    assert rewrite_path(r"D:\Media\Music\A\b.mp3", r"D:\Media\Music", "M:\\Music") \
        == r"M:\Music\A\b.mp3"
    assert rewrite_path(r"D:\x\b.mp3", "/data", "/music") == r"D:\x\b.mp3"
    assert rewrite_path(r"D:\Media\Music\a.mp3", "D:/Media/Music", "/music") == "/music/a.mp3"
