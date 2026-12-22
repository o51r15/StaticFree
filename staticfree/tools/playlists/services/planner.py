"""Pure planning logic: how to turn the playlist Plex has into the one the user wants
with as few API calls as possible. No Plex access here, so it is fully unit-tested.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict


def plan_removals(current: list[tuple[int, str]], target: list[str]) -> list[int]:
    """Playlist item ids to delete: items whose key appears more often now than in the target.

    current: (playlistItemID, ratingKey) in playlist order. Later duplicates are removed first,
    so the earliest copy of a repeated item keeps its place.
    """
    want = Counter(target)
    have = Counter(k for _, k in current)
    remove: list[int] = []
    for pid, key in reversed(current):
        if have[key] > want.get(key, 0):
            remove.append(pid)
            have[key] -= 1
    return remove


def plan_additions(current_keys: list[str], target: list[str]) -> list[str]:
    """Keys to append (with repeats) so the playlist holds every target item."""
    have = Counter(current_keys)
    add: list[str] = []
    for key in target:
        if have[key] > 0:
            have[key] -= 1
        else:
            add.append(key)
    return add


def _lis_indices(seq: list[int]) -> set[int]:
    """Positions in seq that form one longest strictly increasing subsequence (O(n log n))."""
    tails: list[int] = []
    tails_idx: list[int] = []
    prev = [-1] * len(seq)
    for i, v in enumerate(seq):
        j = bisect_left(tails, v)
        if j == len(tails):
            tails.append(v)
            tails_idx.append(i)
        else:
            tails[j] = v
            tails_idx[j] = i
        prev[i] = tails_idx[j - 1] if j > 0 else -1
    keep: set[int] = set()
    i = tails_idx[-1] if tails_idx else -1
    while i != -1:
        keep.add(i)
        i = prev[i]
    return keep


def plan_moves(current: list[tuple[int, str]], target: list[str],
               always_move: set[int] | None = None) -> list[tuple[int, int | None]]:
    """Moves (pid, after_pid) that reorder `current` into `target`. after_pid None = move to the top.

    `current` must already hold exactly the multiset of `target` (after removals and additions).
    Items on the longest increasing subsequence stay put; every other item is moved directly after
    its target predecessor, processed in target order, which always yields the target order.
    `always_move`: item ids that must be placed explicitly even if already in position. Plex gives
    freshly added items an internal sort value that can collide with moved items, so new items are
    always placed explicitly (found in testing against PMS 1.43).
    """
    if Counter(k for _, k in current) != Counter(target):
        raise ValueError("current and target hold different items")
    slots: dict[str, list[int]] = defaultdict(list)
    for pos, key in enumerate(target):
        slots[key].append(pos)
    for key in slots:
        slots[key].reverse()  # pop() hands out the earliest target slot first
    target_pos_of_pid: dict[int, int] = {}
    for pid, key in current:
        target_pos_of_pid[pid] = slots[key].pop()
    seq = [target_pos_of_pid[pid] for pid, _ in current]
    keep_positions = _lis_indices(seq)
    fixed = {current[i][0] for i in keep_positions} - (always_move or set())
    pid_at_target = {pos: pid for pid, pos in target_pos_of_pid.items()}
    moves: list[tuple[int, int | None]] = []
    for pos in range(len(target)):
        pid = pid_at_target[pos]
        if pid in fixed:
            continue
        moves.append((pid, pid_at_target[pos - 1] if pos > 0 else None))
    return moves


def apply_moves(current: list[tuple[int, str]], moves: list[tuple[int, int | None]]) -> list[tuple[int, str]]:
    """Simulate Plex's move semantics (used by tests and as a self-check)."""
    lst = list(current)
    for pid, after in moves:
        idx = next(i for i, (p, _) in enumerate(lst) if p == pid)
        item = lst.pop(idx)
        if after is None:
            lst.insert(0, item)
        else:
            a = next(i for i, (p, _) in enumerate(lst) if p == after)
            lst.insert(a + 1, item)
    return lst


def keys_fingerprint(keys: list[str]) -> str:
    """Cheap fingerprint of a playlist's contents+order, used to detect edits made elsewhere."""
    import hashlib
    return hashlib.sha1("\n".join(keys).encode()).hexdigest()[:16]
