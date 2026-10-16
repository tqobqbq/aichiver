import random

import pytest


def _dp_lcs_len(a, b):
    m, k = len(a), len(b)
    d = [[0] * (k + 1) for _ in range(m + 1)]
    for i in range(m):
        for j in range(k):
            d[i + 1][j + 1] = d[i][j] + 1 if a[i] == b[j] else max(d[i][j + 1], d[i + 1][j])
    return d[m][k]


def test_myers_lcs_matches_reference_and_is_a_valid_alignment():
    from site_package_sdk.template_tree.induce.lcs import _lcs

    cases = [
        ([], []), ([1], []), ([], [1]), ([1, 2, 3], [1, 2, 3]),
        ([1, 2, 3, 4], [2, 4, 1, 3]), (list("ABCABBA"), list("CBABAC")),
        ([1, 1, 1], [1, 1]), (list("xaybzc"), list("abc")),
    ]
    for a, b in cases:
        pairs = _lcs(a, b)
        assert all(a[i] == b[j] for i, j in pairs)                      # every pair is a real match
        assert all(pairs[t][0] < pairs[t + 1][0] and pairs[t][1] < pairs[t + 1][1]
                   for t in range(len(pairs) - 1))                      # strictly increasing both axes
        assert len(pairs) == _dp_lcs_len(a, b)                          # maximal (== reference LCS length)


def test_myers_lcs_keeps_deterministic_tie_breaks_with_compact_trace():
    from site_package_sdk.template_tree.induce.lcs import _lcs

    assert _lcs(["a", "b"], ["b", "a"]) == [(1, 0)]
    assert _lcs(["a", "b", "a"], ["a", "a"]) == [(0, 0), (2, 1)]
    assert _lcs(["x", "a", "b", "y"], ["a", "z", "b"]) == [(1, 0), (2, 2)]


def test_lcs_uses_exact_linear_memory_fallback_after_trace_budget(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.lcs")
    monkeypatch.setattr(induce_mod, "_MYERS_LCS_TRACE_DISTANCE_LIMIT", 0)
    left = list("ABCABBA") * 8
    right = list("CBABAC") * 8

    pairs = induce_mod._lcs(left, right)

    assert all(left[i] == right[j] for i, j in pairs)
    assert all(
        pairs[index][0] < pairs[index + 1][0]
        and pairs[index][1] < pairs[index + 1][1]
        for index in range(len(pairs) - 1)
    )
    assert len(pairs) == _dp_lcs_len(left, right)


def test_linear_memory_lcs_short_circuits_disjoint_large_streams(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.lcs")
    monkeypatch.setattr(induce_mod, "_MYERS_LCS_TRACE_DISTANCE_LIMIT", 0)

    assert induce_mod._lcs(
        [("left", index) for index in range(2_000)],
        [("right", index) for index in range(2_000)],
    ) == []


def test_indexed_lcs_is_exact_for_sparse_and_dense_sequences():
    from site_package_sdk.template_tree.induce.lcs import _indexed_lcs

    cases = [
        ([], []), ([1], []), ([], [1]), ([1, 2, 3], [1, 2, 3]),
        ([1, 2, 3, 4], [2, 4, 1, 3]), (list("ABCABBA"), list("CBABAC")),
        ([1, 1, 1], [1, 1]), (list("xaybzc"), list("abc")),
        (["same"] * 80, ["same"] * 60),
    ]
    for left, right in cases:
        pairs = _indexed_lcs(left, right)
        assert all(left[i] == right[j] for i, j in pairs)
        assert all(
            pairs[index][0] < pairs[index + 1][0]
            and pairs[index][1] < pairs[index + 1][1]
            for index in range(len(pairs) - 1)
        )
        assert len(pairs) == _dp_lcs_len(left, right)


def test_indexed_lcs_preserves_myers_alignment_tie_breaks():
    from site_package_sdk.template_tree.induce.lcs import _indexed_lcs, _lcs

    rng = random.Random(20260715)
    for _case in range(2_000):
        left = [rng.randrange(5) for _ in range(rng.randrange(18))]
        right = [rng.randrange(5) for _ in range(rng.randrange(18))]
        assert _indexed_lcs(left, right) == _lcs(left, right)


def test_indexed_lcs_bounds_dense_high_distance_alignment(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.lcs")
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MYERS_FAST_DISTANCE", 0)
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MATCH_DENSITY", 1)
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MATCH_LIMIT", 80)
    left = ["a"] * 20 + ["b"] * 20
    right = ["b"] * 20 + ["a"] * 20

    with pytest.raises(induce_mod._LcsBudgetExceeded):
        induce_mod._indexed_lcs(left, right)
