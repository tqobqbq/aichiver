"""Deterministic exact LCS implementations and resource budgets."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from typing import Callable

_SPARSE_LCS_MYERS_FAST_DISTANCE = 160
_SPARSE_LCS_MATCH_DENSITY = 64
_SPARSE_LCS_MATCH_LIMIT = 1_000_000
_MYERS_LCS_TRACE_DISTANCE_LIMIT = 1_024

_Lcs = Callable[[list[tuple], list[tuple]], list[tuple[int, int]]]

class _LcsBudgetExceeded(RuntimeError):
    """The exact incremental matcher encountered a deliberately bounded shape."""


def _myers_lcs(
    a: list[tuple],
    b: list[tuple],
    *,
    max_distance: int | None = None,
) -> list[tuple[int, int]] | None:
    """Myers alignment, returning ``None`` when a distance bound is exceeded."""
    n, m = len(a), len(b)
    if n == 0 or m == 0:
        return []
    off = n + m
    stop = off if max_distance is None else min(off, max_distance)
    v = [0] * (2 * off + 1)
    trace: list[list[int]] = []
    for d in range(stop + 1):
        trace.append(v[off - d:off + d + 1])
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v[off + k - 1] < v[off + k + 1]):
                x = v[off + k + 1]                  # extend the snake downward (skip b[y])
            else:
                x = v[off + k - 1] + 1              # extend rightward (skip a[x])
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[off + k] = x
            if x >= n and y >= m:
                return _backtrack(trace, n, m)
    return None


def _lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Matched ``(i, j)`` index pairs of a longest common subsequence — Myers O(ND).

    For same-template pages the edit distance ``D`` is small, so this is near-linear.
    Trace rows retain only the active ``[-d, d]`` diagonals, using O(D²) backtracking
    memory instead of copying the full O(N+M) frontier for every edit distance.  A
    bounded trace prevents adversarially different large pages from exhausting the
    native allocator; those rare shapes use exact Hirschberg reconstruction with
    linear auxiliary memory instead.
    """
    fast = _myers_lcs(
        a,
        b,
        max_distance=_MYERS_LCS_TRACE_DISTANCE_LIMIT,
    )
    return fast if fast is not None else _linear_space_lcs(a, b)


def _linear_space_lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Exact Hirschberg LCS reconstruction using O(len(b)) auxiliary memory.

    This is the safety path for dense, high-distance streams.  It deliberately
    optimizes memory rather than the common-case wall time; normal page pairs stay
    on bounded Myers or the sparse indexed matcher.
    """
    if not a or not b or not set(a).intersection(b):
        return []

    def solve(
        left: list[tuple],
        right: list[tuple],
        left_offset: int,
        right_offset: int,
    ) -> list[tuple[int, int]]:
        if not left or not right:
            return []
        if len(left) == 1:
            try:
                index = right.index(left[0])
            except ValueError:
                return []
            return [(left_offset, right_offset + index)]

        middle = len(left) // 2
        prefix = _lcs_length_row(left[:middle], right)
        suffix = _lcs_length_row(left[middle:][::-1], right[::-1])
        split = max(
            range(len(right) + 1),
            key=lambda index: (prefix[index] + suffix[len(right) - index], -index),
        )
        return solve(
            left[:middle],
            right[:split],
            left_offset,
            right_offset,
        ) + solve(
            left[middle:],
            right[split:],
            left_offset + middle,
            right_offset + split,
        )

    return solve(a, b, 0, 0)


def _lcs_length_row(a: list[tuple], b: list[tuple]) -> list[int]:
    previous = [0] * (len(b) + 1)
    for left in a:
        current = [0]
        for index, right in enumerate(b, 1):
            current.append(
                previous[index - 1] + 1
                if left == right
                else max(previous[index], current[-1])
            )
        previous = current
    return previous


def _indexed_lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    """Exact sparse LCS using a key-position index and Hunt--Szymanski.

    HTML alignment keys are usually sparse after parent-context enrichment and
    iterator collapse.  Indexing the matching positions therefore makes the
    common case proportional to the input plus the actual match pairs instead
    of the edit distance.  A bounded Myers fast path handles low-distance dense
    keys; dense high-distance ambiguity raises a budget signal so certification
    can use a memory-safe fallback.
    """
    if not a or not b:
        return []
    if abs(len(a) - len(b)) <= _SPARSE_LCS_MYERS_FAST_DISTANCE:
        fast = _myers_lcs(a, b, max_distance=_SPARSE_LCS_MYERS_FAST_DISTANCE)
        if fast is not None:
            return fast
    positions: defaultdict[tuple, list[int]] = defaultdict(list)
    for index, key in enumerate(b):
        positions[key].append(index)
    match_pairs = sum(len(positions.get(key, ())) for key in a)
    dense_limit = min(
        _SPARSE_LCS_MATCH_LIMIT,
        _SPARSE_LCS_MATCH_DENSITY * (len(a) + len(b)),
    )
    if match_pairs > dense_limit:
        raise _LcsBudgetExceeded(
            f"dense alignment exceeds incremental match budget: {match_pairs}>{dense_limit}"
        )

    tail_positions: list[int] = []
    tail_nodes: list[int] = []
    nodes: list[tuple[int, int, int]] = []
    for left_index, key in enumerate(a):
        for right_index in reversed(positions.get(key, ())):
            length = bisect_left(tail_positions, right_index)
            previous = tail_nodes[length - 1] if length else -1
            node_index = len(nodes)
            nodes.append((left_index, right_index, previous))
            if length == len(tail_positions):
                tail_positions.append(right_index)
                tail_nodes.append(node_index)
            elif right_index < tail_positions[length]:
                tail_positions[length] = right_index
                tail_nodes[length] = node_index

    if not tail_nodes:
        return []
    pairs: list[tuple[int, int]] = []
    node_index = tail_nodes[-1]
    while node_index >= 0:
        left_index, right_index, node_index = nodes[node_index]
        pairs.append((left_index, right_index))
    pairs.reverse()
    return pairs


def _trace_value(row: list[int], d: int, k: int) -> int:
    index = d + k
    return row[index] if 0 <= index < len(row) else 0


def _backtrack(trace: list[list[int]], n: int, m: int) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    x, y = n, m
    for d in range(len(trace) - 1, -1, -1):
        row = trace[d]
        k = x - y
        prev_k = (
            k + 1
            if k == -d or (k != d and _trace_value(row, d, k - 1) < _trace_value(row, d, k + 1))
            else k - 1
        )
        prev_x = _trace_value(row, d, prev_k)
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:            # diagonal run = matched tokens
            pairs.append((x - 1, y - 1))
            x -= 1
            y -= 1
        x, y = prev_x, prev_y
    pairs.reverse()
    return pairs
