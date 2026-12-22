import pytest

from staticfree.tools.playlists.services.housekeeping import (
    find_duplicates,
    interleave,
    merge,
    norm,
    pick_keeper,
    split,
)


def tr(key, artist, title, dur=200000, bitrate=320, guid=None):
    return {"key": str(key), "type": "track", "artist": artist, "title": title, "duration": dur,
            "bitrate": bitrate, "guid": guid}


def test_norm_strips_versions_and_feat():
    assert norm("Hey Jude - Remastered 2015") == "hey jude"
    assert norm("Hey Jude (2009 Remaster)") == "hey jude"
    assert norm("Song (feat. Someone)") == "song"
    assert norm("Beyoncé & Jay-Z") == "beyonce and jay z"
    assert norm("The Beatles") == "beatles"
    assert norm("Hey Jude (Live)") == "hey jude live"  # live versions stay distinct


def test_duplicates_by_name_and_duration():
    items = [tr(1, "ABBA", "Waterloo", 165000), tr(2, "Abba", "Waterloo (Remastered)", 166500),
             tr(3, "ABBA", "Waterloo", 240000), tr(4, "ABBA", "SOS", 200000)]
    assert find_duplicates(items) == [[0, 1]]


def test_duplicates_by_guid_and_merge_groups():
    items = [tr(1, "A", "X", guid="plex://track/1"), tr(2, "B", "Y", guid="plex://track/1"),
             tr(3, "B", "Y", guid="local://9")]
    assert find_duplicates(items) == [[0, 1, 2]]


def test_local_guids_do_not_match():
    items = [tr(1, "A", "X", guid="local://1"), tr(2, "B", "Y", guid="local://1")]
    assert find_duplicates(items) == []


def test_episode_and_movie_duplicates():
    eps = [{"key": "1", "type": "episode", "show": "Arrow", "season": 1, "episode": 2, "title": "a"},
           {"key": "2", "type": "episode", "show": "Arrow", "season": 1, "episode": 2, "title": "b"},
           {"key": "3", "type": "movie", "title": "Thor", "year": 2011},
           {"key": "4", "type": "movie", "title": "Thor", "year": 2011}]
    assert find_duplicates(eps) == [[0, 1], [2, 3]]


def test_pick_keeper():
    items = [tr(1, "A", "X", bitrate=128), tr(2, "A", "X", bitrate=320)]
    assert pick_keeper(items, [0, 1], "first") == 0
    assert pick_keeper(items, [0, 1], "best") == 1


def test_split_by_duration_and_count():
    items = [tr(i, "A", str(i), dur=10 * 60000) for i in range(10)]  # 10 x 10 min
    chunks = split(items, max_ms=30 * 60000)
    assert [len(c) for c in chunks] == [3, 3, 3, 1]
    assert [len(c) for c in split(items, max_count=4)] == [4, 4, 2]
    with pytest.raises(ValueError):
        split(items)


def test_split_keeps_oversized_item_alone():
    items = [tr(1, "A", "a", dur=100), tr(2, "A", "b", dur=1000), tr(3, "A", "c", dur=100)]
    assert [len(c) for c in split(items, max_ms=500)] == [1, 1, 1]


def test_merge():
    a = [tr(1, "A", "X"), tr(2, "A", "Y")]
    b = [tr(2, "A", "Y"), tr(3, "A", "X (Remastered)")]
    assert [i["key"] for i in merge([a, b])] == ["1", "2", "3"]
    assert [i["key"] for i in merge([a, b], drop_likely_duplicates=True)] == ["1", "2"]


def test_interleave():
    s1 = [{"key": f"a{i}"} for i in range(3)]
    s2 = [{"key": f"b{i}"} for i in range(1)]
    assert [i["key"] for i in interleave([s1, s2])] == ["a0", "b0", "a1", "a2"]
    assert [i["key"] for i in interleave([s1, s2], block=2)] == ["a0", "a1", "b0", "a2"]
