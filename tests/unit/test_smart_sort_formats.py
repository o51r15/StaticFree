"""Smart rules -> Plex filters, kept-sorted ordering, and imports from other apps' export formats."""
import plistlib

import pytest

from staticfree.tools.playlists.services import autosort, formats, smart
from staticfree.tools.playlists.services.plexdata import PlaylistError

# --- smart rules ----------------------------------------------------------------------

def _field(kind, fid):
    return smart.FIELDS[kind][fid][1]


def test_single_rule_is_a_plain_filter():
    f = smart.build_filters("music", {"rules": [{"field": "artist", "op": "contains", "value": " Queen "}]})
    assert f == {_field("music", "artist") + smart.OPERATORS["string"]["contains"][1]: "Queen"}


def test_match_all_and_any_group():
    rules = [{"field": "genre", "op": "is", "value": "Rock"}, {"field": "year", "op": "gt", "value": "1990"}]
    assert list(smart.build_filters("music", {"rules": rules})) == ["and"]
    f = smart.build_filters("music", {"rules": rules, "match": "any"})
    assert list(f) == ["or"] and len(f["or"]) == 2
    assert list(f["or"][1].values()) == [1990]


def test_empty_rules_mean_no_filter():
    assert smart.build_filters("movie", {"rules": [{"field": ""}]}) is None


def test_stars_are_out_of_ten_and_clamped():
    f = smart.build_filters("movie", {"rules": [{"field": "rating", "op": "gt", "value": 9}]})
    assert list(f.values()) == [10]


def test_dates_become_relative():
    f = smart.build_filters("music", {"rules": [{"field": "added", "op": "within", "amount": 3, "unit": "months"}]})
    assert list(f.values()) == ["3mon"]


def test_boolean_values():
    f = smart.build_filters("movie", {"rules": [{"field": "unwatched", "op": "is", "value": "true"}]})
    assert list(f.values()) == [1]


@pytest.mark.parametrize("rule", [
    {"field": "nope", "op": "is", "value": "x"},
    {"field": "artist", "op": "gt", "value": "x"},          # operator not valid for text
    {"field": "artist", "op": "contains", "value": "  "},   # empty value
    {"field": "year", "op": "is", "value": "abc"},
    {"field": "decade", "op": "gt", "value": 1990},         # Plex ignores decade compares, so we only allow "is"
])
def test_bad_rules_are_refused_plainly(rule):
    with pytest.raises(PlaylistError):
        smart.build_filters("music", {"rules": [rule]})


def test_limit_and_order():
    assert smart._limit({"limit": "25"}) == 25
    assert smart._limit({"limit": "0"}) is None and smart._limit({"limit": "x"}) is None
    assert smart._sort("music", {"order": "most_played"})
    assert smart._sort("music", {"order": "bogus"}) is None


# --- kept sorted ------------------------------------------------------------------------

def test_added_desc_puts_new_items_first():
    items = [{"key": "a", "pid": 1}, {"key": "b", "pid": 3}, {"key": "new"}, {"key": "c", "pid": 2}]
    assert autosort.order(items, "added_desc") == ["new", "b", "c", "a"]


def test_released_both_ways_and_stable_ties():
    items = [{"key": "x", "year": 2001}, {"key": "y", "aired": "1999-05-01"}, {"key": "z", "year": 2001},
             {"key": "u"}]
    assert autosort.order(items, "released") == ["y", "x", "z", "u"]
    # newest first; unknown dates sort as newest; ties keep their current order
    assert autosort.order(items, "released_desc") == ["u", "x", "z", "y"]


def test_artist_and_show_orders():
    tracks = [{"key": "2", "artist": "beta", "album": "A", "track": 1},
              {"key": "1", "artist": "Alpha", "album": "B", "track": 2},
              {"key": "0", "artist": "Alpha", "album": "B", "track": 1}]
    assert autosort.order(tracks, "artist") == ["0", "1", "2"]
    eps = [{"key": "b", "show": "S", "season": 2, "episode": 1}, {"key": "a", "show": "S", "season": 1, "episode": 9}]
    assert autosort.order(eps, "show") == ["a", "b"]


def test_unknown_mode():
    with pytest.raises(PlaylistError):
        autosort.order([], "nope")


# --- imports from other apps ------------------------------------------------------------

EXPORTIFY = ('"Track URI","Track Name","Artist URI(s)","Artist Name(s)","Album Name","Duration (ms)"\n'
             '"spotify:track:1","Under Pressure","x","Queen, David Bowie","Hot Space","248440"\n')


def test_exportify_csv():
    [e] = formats.parse_watchorder(EXPORTIFY)
    assert (e.kind, e.artist, e.title, e.duration_ms) == ("track", "Queen", "Under Pressure", 248440)


def test_tunemymusic_and_soundiiz_csv():
    [a] = formats.parse_watchorder("Track name,Artist name,Album,Playlist name,Type,ISRC\nYellow,Coldplay,Parachutes,Mix,Playlist,X\n")
    assert (a.artist, a.title) == ("Coldplay", "Yellow")
    [b] = formats.parse_watchorder("title,artist,album,isrc\nHurt,Johnny Cash,American IV,Y\n")
    assert (b.artist, b.title) == ("Johnny Cash", "Hurt")


def test_itunes_text_export_is_tab_separated():
    text = "Name\tArtist\tAlbum\tTime\nHello\tAdele\t25\t295\nSkyfall\tAdele\tSkyfall\t4:46\n"
    a, b = formats.parse_watchorder(text)
    assert (a.artist, a.title, a.duration_ms) == ("Adele", "Hello", 295000)
    assert b.duration_ms == 286000


def test_plain_watch_order_still_works():
    es = formats.parse_watchorder("Star Trek S01E01\nThe Matrix (1999)\n")
    assert [e.kind for e in es] == ["episode", "movie"]


def _library(**extra) -> bytes:
    lib = {
        "Tracks": {
            "1": {"Track ID": 1, "Name": "Song One", "Artist": "Band", "Total Time": 200000,
                  "Location": "file://localhost/C:/Users/me/Music/Band/Album/01%20Song%20One.mp3"},
            "2": {"Track ID": 2, "Name": "Streamed", "Artist": "Other"},
            "3": {"Track ID": 3, "Name": "On NAS", "Artist": "Band",
                  "Location": "file://nas/music/Band/03%20On%20NAS.flac"},
        },
        "Playlists": [
            {"Name": "Library", "Master": True, "Playlist Items": [{"Track ID": 1}]},
            {"Name": "Music", "Distinguished Kind": 4, "Playlist Items": [{"Track ID": 1}]},
            {"Name": "My folder", "Folder": True, "Playlist Items": [{"Track ID": 1}]},
            {"Name": "Road trip", "Playlist Items": [{"Track ID": 1}, {"Track ID": 2}, {"Track ID": 99}, {"Track ID": 3}]},
            {"Name": "Empty"},
        ],
        **extra,
    }
    return plistlib.dumps(lib)


def test_itunes_library_xml():
    data = _library()
    assert formats.looks_like_itunes(data)
    [(name, es)] = formats.parse_itunes_library(data)
    assert name == "Road trip"
    assert [e.path for e in es] == ["C:/Users/me/Music/Band/Album/01 Song One.mp3", None, "//nas/music/Band/03 On NAS.flac"]
    assert [e.kind for e in es] == ["file", "track", "file"]
    assert (es[1].artist, es[1].title) == ("Other", "Streamed")
    assert es[0].duration_ms == 200000


def test_not_an_itunes_file():
    assert not formats.looks_like_itunes(b"#EXTM3U\n/music/a.mp3\n")
    with pytest.raises(ValueError):
        formats.parse_itunes_library(b"<?xml version='1.0'?><plist><dict></dict></plist>")
    with pytest.raises(ValueError):
        formats.parse_itunes_library(b"garbage")
