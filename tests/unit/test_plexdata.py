from staticfree.tools.playlists.services.plexdata import browse_entry, normalize_item


def test_normalize_track():
    m = {"type": "track", "ratingKey": 5, "playlistItemID": 9, "title": "Song", "grandparentTitle": "Band",
         "parentTitle": "Album", "parentYear": 1999, "duration": 1000, "viewCount": 2, "index": 3,
         "Guid": [{"id": "mbid://x"}], "Media": [{"bitrate": 320, "audioCodec": "mp3", "Part": [{"file": "/m/a.mp3"}]}]}
    d = normalize_item(m)
    assert d["key"] == "5" and d["pid"] == 9 and d["artist"] == "Band" and d["album"] == "Album"
    assert d["year"] == 1999 and d["file"] == "/m/a.mp3" and d["guids"] == ["mbid://x"] and d["watched"]


def test_normalize_track_prefers_track_artist():
    d = normalize_item({"type": "track", "ratingKey": 1, "grandparentTitle": "Various Artists", "originalTitle": "Real"})
    assert d["artist"] == "Real" and d["album_artist"] == "Various Artists"


def test_normalize_episode_without_media():
    d = normalize_item({"type": "episode", "ratingKey": 2, "grandparentTitle": "Show", "parentIndex": 1, "index": 4})
    assert d["show"] == "Show" and d["season"] == 1 and d["episode"] == 4 and d["file"] is None and not d["watched"]


def test_browse_entry():
    e = browse_entry({"type": "episode", "ratingKey": 3, "title": "Pilot", "grandparentTitle": "Arrow",
                      "parentIndex": 1, "index": 1, "duration": 5})
    assert e["leaf"] and e["sub"] == "Arrow · S01E01"
    a = browse_entry({"type": "album", "ratingKey": 4, "title": "A", "parentTitle": "B", "leafCount": 10})
    assert not a["leaf"] and a["count"] == 10 and a["sub"] == "B"
