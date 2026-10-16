from __future__ import annotations

import pytest

from aichiver.keyword_matcher import (
    AtomicKeywordMatcher,
    KeywordMatcherSnapshot,
    MAX_MATCHER_SNAPSHOT_BYTES,
    MAX_MATCHER_TERM_BYTES,
)


def test_matcher_snapshot_normalizes_deduplicates_and_matches_fixed_boundaries() -> None:
    snapshot = KeywordMatcherSnapshot.from_terms(
        version="terms-1",
        canonical_name=" River  Archive ",
        aliases=("RIVER ARCHIVE", "河流"),
        approved_terms=("Flood Plain", "河流"),
        negative_terms=("casino",),
    )

    assert snapshot.primary_terms == ("river archive", "河流")
    assert snapshot.approved_terms == ("flood plain",)
    assert snapshot.match("A RIVER ARCHIVE flood plain; not casinos.").primary_hits == (
        "river archive",
    )
    assert snapshot.match("A RIVER ARCHIVE flood plain; not casinos.").approved_hits == (
        "flood plain",
    )
    assert snapshot.match("casinos").negative_hits == ()
    assert snapshot.match("casino").negative_hits == ("casino",)


def test_matcher_snapshot_rejects_ambiguous_or_unbounded_terms() -> None:
    with pytest.raises(ValueError, match="overlap"):
        KeywordMatcherSnapshot(
            version="bad",
            primary_terms=("topic",),
            negative_terms=("TOPIC",),
        )
    with pytest.raises(ValueError, match="UTF-8 bytes"):
        KeywordMatcherSnapshot(
            version="bad",
            approved_terms=("界" * (MAX_MATCHER_TERM_BYTES + 1),),
        )
    oversized = tuple(
        f"{index:04d}-" + "x" * 195
        for index in range(MAX_MATCHER_SNAPSHOT_BYTES // 200 + 2)
    )
    with pytest.raises(ValueError, match="snapshot exceeds"):
        KeywordMatcherSnapshot(version="bad", approved_terms=oversized)


def test_atomic_matcher_swap_preserves_immutable_reader_snapshots() -> None:
    first = KeywordMatcherSnapshot(version="terms-1", approved_terms=("alpha",))
    second = KeywordMatcherSnapshot(version="terms-2", approved_terms=("alpha", "beta"))
    owner = AtomicKeywordMatcher(first)

    observed = owner.snapshot()
    previous = owner.replace(second)

    assert previous is first
    assert observed is first
    assert observed.match("beta").has_positive is False
    assert owner.snapshot() is second
    assert owner.match("alpha beta").approved_hits == ("alpha", "beta")
    assert not hasattr(owner, "_lock")


@pytest.mark.parametrize("term", ["a" * 255, "界" * 170 + "ab"])
def test_matcher_accepts_terms_at_the_shared_word_length_boundaries(term: str) -> None:
    snapshot = KeywordMatcherSnapshot(version="bounds", approved_terms=(term,))

    assert snapshot.match(term).approved_hits == (term,)


def test_matcher_rejects_a_term_beyond_the_shared_character_bound() -> None:
    with pytest.raises(ValueError, match="255 characters"):
        KeywordMatcherSnapshot(version="bounds", approved_terms=("a" * 256,))
