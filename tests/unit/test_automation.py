import pytest

from staticfree.tools.playlists.services import folders
from staticfree.tools.playlists.services.health import plan_repair
from staticfree.tools.playlists.services.plexdata import PlaylistError
from staticfree.tools.playlists.services.progress import plan

# --- progress mode ------------------------------------------------------------------

def test_progress_hides_watched_in_order():
    master, hidden, target = plan(["a", "b", "c", "d"], [], [("a", True), ("b", True), ("c", False), ("d", False)])
    assert master == ["a", "b", "c", "d"] and hidden == ["a", "b"] and target == ["c", "d"]


def test_progress_keeps_hidden_items_in_master():
    master, hidden, target = plan(["a", "b", "c", "d"], ["a", "b"], [("c", True), ("d", False)])
    assert master == ["a", "b", "c", "d"] and hidden == ["a", "b", "c"] and target == ["d"]


def test_progress_respects_items_added_in_plex():
    master, hidden, target = plan(["a", "b", "c"], ["a"], [("b", False), ("x", False), ("c", False), ("y", False)])
    assert master == ["a", "b", "x", "c", "y"] and target == ["b", "x", "c", "y"]


def test_progress_item_added_at_front():
    master, _, target = plan(["a", "b"], [], [("x", False), ("a", False), ("b", False)])
    assert master == ["x", "a", "b"] and target == ["x", "a", "b"]


def test_progress_drops_items_removed_in_plex():
    master, hidden, target = plan(["a", "b", "c", "d"], ["a"], [("b", False), ("d", False)])
    assert master == ["a", "b", "d"] and target == ["b", "d"]


def test_progress_all_watched_keeps_one():
    master, hidden, target = plan(["a", "b"], ["a"], [("b", True)])
    assert hidden == ["a", "b"] and target == ["b"]


def test_progress_unchanged_when_nothing_watched():
    current = [("a", False), ("b", False)]
    assert plan(["a", "b"], [], current)[2] == ["a", "b"]


# --- health / repair ------------------------------------------------------------------

def test_repair_puts_item_back_in_place():
    assert plan_repair(["a", "b", "c", "d"], ["a", "c", "d"], {"b": "B"}) == ["a", "B", "c", "d"]


def test_repair_keeps_user_changes():
    # user added x and moved d up since the baseline
    assert plan_repair(["a", "b", "c", "d"], ["d", "a", "c", "x"], {"b": "B"}) == ["d", "a", "B", "c", "x"]


def test_repair_first_and_consecutive():
    assert plan_repair(["a", "b", "c"], ["c"], {"a": "A", "b": "B"}) == ["A", "B", "c"]


def test_repair_skips_if_already_present():
    assert plan_repair(["a", "b"], ["a", "B"], {"b": "B"}) == ["a", "B"]


# --- folder paths ---------------------------------------------------------------------

def test_folder_paths_stay_inside(tmp_path, monkeypatch):
    monkeypatch.setattr(folders, "root", lambda: tmp_path)
    assert folders.safe_path("mix.m3u8") == (tmp_path / "mix.m3u8").resolve()
    assert folders.safe_path("sub/mix.m3u") == (tmp_path / "sub" / "mix.m3u").resolve()
    for bad in ("../x.m3u8", "..\\x.m3u8", "/etc/x.m3u8", "C:\\x.m3u8", "mix.txt", "sub/../../x.m3u", ""):
        with pytest.raises(PlaylistError):
            folders.safe_path(bad)
