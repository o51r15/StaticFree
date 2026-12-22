import random

import pytest

from staticfree.tools.playlists.services.planner import (
    apply_moves,
    plan_additions,
    plan_moves,
    plan_removals,
)


def full_sync(current_keys, target):
    """Simulate the whole remove/add/move pipeline the way edit.sync_to runs it."""
    current = [(i + 1, k) for i, k in enumerate(current_keys)]
    removes = set(plan_removals(current, target))
    current = [c for c in current if c[0] not in removes]
    next_pid = 1000
    for k in plan_additions([k for _, k in current], target):
        current.append((next_pid, k))
        next_pid += 1
    moves = plan_moves(current, target)
    result = apply_moves(current, moves)
    return [k for _, k in result], len(removes), moves


def test_noop():
    keys = list("abcdef")
    out, nrem, moves = full_sync(keys, keys)
    assert out == keys and nrem == 0 and moves == []


def test_reverse():
    keys = list("abcdef")
    out, _, moves = full_sync(keys, keys[::-1])
    assert out == keys[::-1]
    assert len(moves) == 5  # LIS of a reversed list is 1


def test_one_moved_item_is_one_call():
    keys = list("abcdefghij")
    target = ["j"] + keys[:-1]
    out, _, moves = full_sync(keys, target)
    assert out == target and len(moves) == 1 and moves[0][1] is None


def test_remove_add_and_duplicates():
    out, nrem, _ = full_sync(list("aabxc"), list("cabbd"))
    assert out == list("cabbd") and nrem == 2  # one 'a' and the 'x'


def test_removals_drop_later_duplicates():
    current = [(1, "a"), (2, "b"), (3, "a")]
    assert plan_removals(current, ["a", "b"]) == [3]


def test_move_requires_same_items():
    with pytest.raises(ValueError):
        plan_moves([(1, "a")], ["b"])


@pytest.mark.parametrize("seed", range(40))
def test_random(seed):
    rnd = random.Random(seed)
    pool = [str(i) for i in range(25)]
    current = [rnd.choice(pool) for _ in range(rnd.randint(0, 40))]
    target = [rnd.choice(pool) for _ in range(rnd.randint(0, 40))]
    out, _, _ = full_sync(current, target)
    assert out == target


def test_mostly_sorted_is_cheap():
    keys = [str(i) for i in range(1000)]
    shuffled = keys[:]
    for i in range(0, 1000, 100):  # 10 items out of place
        shuffled[i], shuffled[i + 1] = shuffled[i + 1], shuffled[i]
    _, _, moves = full_sync(shuffled, keys)
    assert len(moves) <= 10
