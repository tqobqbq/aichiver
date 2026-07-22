from __future__ import annotations

import hashlib
from enum import IntEnum
from typing import Iterable

from webarchiver.candidate_discovery.types import SparseFeatureVector, UrlCandidate
from webarchiver.scoring.lexical import (
    grapheme_ngrams,
    normalize_text,
    word_phrases,
    word_tokens,
)
from webarchiver.scoring.link_context import LinkDomContext, text_length_bucket


HASH_DIM = 2**22
FEATURE_NAMESPACE_BITS = 3
FEATURE_NAMESPACE_SHIFT = 22 - FEATURE_NAMESPACE_BITS
FEATURE_NAMESPACE_SIZE = 1 << FEATURE_NAMESPACE_SHIFT
FEATURE_NAMESPACE_MASK = FEATURE_NAMESPACE_SIZE - 1

_TEXT_TOKENS_PER_CHANNEL = 8
_TEXT_PHRASES_PER_CHANNEL = 8
_TEXT_NGRAMS_PER_CHANNEL = 48
_TEXT_GRAPHEME_MIN_N = 2
_TEXT_GRAPHEME_MAX_N = 6
_LEXICON_FEATURE_BUDGET = 32
_INTERACTION_FEATURE_BUDGET = 16


class FeatureNamespace(IntEnum):
    """Recoverable channel encoded in the high bits of every feature id."""

    STRUCTURE = 0
    ANCHOR = 1
    CONTEXT_LEFT = 2
    CONTEXT_RIGHT = 3
    CONTEXT = 4
    LEXICON = 5
    INTERACTION = 6
    RESERVED_7 = 7


def hashed_feature_vector(
    candidate: UrlCandidate,
    *,
    source_page_score: int = 0,
) -> SparseFeatureVector:
    """Build a bounded, channel-recoverable vector from visible evidence."""

    dom = candidate.dom or LinkDomContext()
    anchor_text = normalize_text(candidate.anchor_text)
    context_text = normalize_text(candidate.surrounding_text)
    anchor_words = word_tokens(anchor_text)
    context_texts = _split_context_text(
        anchor_text,
        context_text,
    )
    context_words = word_tokens(context_text)

    structure_names = {
        f"dom_region={dom.region}",
        f"dom_path={'/'.join(dom.tag_path) if dom.tag_path else 'unknown'}",
        f"container_tag={dom.container_tag}",
        f"link_position={dom.link_position}",
        f"container_link_count={dom.link_count_bucket}",
        f"container_text_length={dom.container_text_length_bucket}",
        f"source_topic_bucket={_score_bucket(source_page_score)}",
        f"anchor_present={bool(anchor_text)}",
        f"anchor_length={text_length_bucket(len(anchor_text))}",
        f"anchor_token_count={_count_bucket(len(anchor_words))}",
        f"context_present={bool(context_text)}",
        f"context_length={text_length_bucket(len(context_text))}",
        f"context_token_count={_count_bucket(len(context_words))}",
    }
    anchor_names = _bounded_text_feature_names("anchor", anchor_text)
    context_names_by_namespace = {
        namespace: _bounded_text_feature_names(prefix, text)
        for namespace, prefix, text in context_texts
    }
    context_names = tuple(
        name
        for names in context_names_by_namespace.values()
        for name in names
    )
    lexicon_names = _bounded_lexicon_feature_names(
        candidate.score.feature_log.get("matched_signals", [])
    )
    interaction_names = _bounded_interaction_feature_names(
        dom.region,
        anchor_names,
        context_names,
    )

    indices: set[int] = set()
    for namespace, names in (
        (FeatureNamespace.STRUCTURE, structure_names),
        (FeatureNamespace.ANCHOR, anchor_names),
        *context_names_by_namespace.items(),
        (FeatureNamespace.LEXICON, lexicon_names),
        (FeatureNamespace.INTERACTION, interaction_names),
    ):
        indices.update(_hash_name(name, namespace=namespace) for name in names)
    return tuple(sorted(indices))


def feature_namespace(index: int) -> FeatureNamespace:
    """Recover a feature channel without changing SparseFeatureVector."""

    if not isinstance(index, int) or isinstance(index, bool):
        raise TypeError("feature index must be an integer")
    if index < 0 or index >= HASH_DIM:
        raise ValueError(f"feature index must be in [0, {HASH_DIM})")
    return FeatureNamespace(index >> FEATURE_NAMESPACE_SHIFT)


def partition_feature_vector(
    vector: Iterable[int],
) -> dict[FeatureNamespace, tuple[int, ...]]:
    """Group an existing sparse vector by its encoded channel."""

    grouped: dict[FeatureNamespace, list[int]] = {}
    for index in vector:
        namespace = feature_namespace(index)
        grouped.setdefault(namespace, []).append(index)
    return {
        namespace: tuple(sorted(set(indices)))
        for namespace, indices in grouped.items()
    }


def _split_context_text(
    anchor_text: str | None,
    surrounding_text: str | None,
) -> tuple[tuple[FeatureNamespace, str, str | None], ...]:
    """Split anchor-centred context into recoverable left/right channels.

    ``extract_links`` places the anchor between the two context slices.  A
    manually assembled candidate may not include the anchor; that text stays
    in the generic context namespace instead of being assigned an arbitrary
    direction.
    """

    normalized_context = normalize_text(surrounding_text)
    normalized_anchor = normalize_text(anchor_text)
    if not normalized_context:
        return (
            (FeatureNamespace.CONTEXT_LEFT, "context_left", None),
            (FeatureNamespace.CONTEXT_RIGHT, "context_right", None),
            (FeatureNamespace.CONTEXT, "context", None),
        )
    if not normalized_anchor or len(normalized_anchor) > len(normalized_context):
        return ((FeatureNamespace.CONTEXT, "context", normalized_context),)

    positions: list[int] = []
    cursor = 0
    while True:
        position = normalized_context.find(normalized_anchor, cursor)
        if position < 0:
            break
        positions.append(position)
        cursor = position + 1
    if not positions:
        return ((FeatureNamespace.CONTEXT, "context", normalized_context),)

    target_center = (len(normalized_context) - len(normalized_anchor)) / 2.0
    position = min(positions, key=lambda item: (abs(item - target_center), item))
    return (
        (
            FeatureNamespace.CONTEXT_LEFT,
            "context_left",
            normalized_context[:position].strip() or None,
        ),
        (
            FeatureNamespace.CONTEXT_RIGHT,
            "context_right",
            normalized_context[position + len(normalized_anchor) :].strip() or None,
        ),
    )


def _bounded_text_feature_names(prefix: str, text: str | None) -> tuple[str, ...]:
    normalized = normalize_text(text)
    if not normalized:
        return ()

    groups = (
        (
            "word",
            (f"{prefix}_word={token}" for token in word_tokens(normalized)),
            _TEXT_TOKENS_PER_CHANNEL,
        ),
        (
            "phrase",
            (
                f"{prefix}_phrase={phrase}"
                for phrase in word_phrases(normalized, min_words=2, max_words=3)
            ),
            _TEXT_PHRASES_PER_CHANNEL,
        ),
        (
            "ngram",
            (
                f"{prefix}_ngram={gram}"
                for gram in grapheme_ngrams(
                    normalized,
                    min_n=_TEXT_GRAPHEME_MIN_N,
                    max_n=_TEXT_GRAPHEME_MAX_N,
                    unique=True,
                )
            ),
            _TEXT_NGRAMS_PER_CHANNEL,
        ),
    )
    selected: list[str] = []
    for stratum, names, budget in groups:
        selected.extend(
            _deterministic_sample(
                names,
                budget=budget,
                seed=f"{prefix}\0{stratum}",
            )
        )
    return tuple(selected)


def _bounded_lexicon_feature_names(signals: object) -> tuple[str, ...]:
    if not isinstance(signals, (list, tuple)):
        return ()
    names = (
        f"matched={signal}"
        for signal in signals
        if isinstance(signal, str) and signal
    )
    return _deterministic_sample(
        names,
        budget=_LEXICON_FEATURE_BUDGET,
        seed="lexicon",
    )


def _bounded_interaction_feature_names(
    region: str,
    anchor_names: tuple[str, ...],
    context_names: tuple[str, ...],
) -> tuple[str, ...]:
    # A small explicit cross is enough for the linear model to distinguish the
    # same text in main content from boilerplate regions.  The direct features
    # remain present independently.
    names = (
        f"region={region}|{name}"
        for name in (*anchor_names, *context_names)
        if "_word=" in name or "_phrase=" in name
    )
    return _deterministic_sample(
        names,
        budget=_INTERACTION_FEATURE_BUDGET,
        seed=f"interaction\0{region}",
    )


def _deterministic_sample(
    names: Iterable[str],
    *,
    budget: int,
    seed: str,
) -> tuple[str, ...]:
    """Select stable bottom-k names within one channel/stratum budget."""

    if budget <= 0:
        return ()
    unique = tuple(dict.fromkeys(names))
    if len(unique) <= budget:
        return unique
    return tuple(
        sorted(
            unique,
            key=lambda name: (_sample_rank(seed, name), name),
        )[:budget]
    )


def _sample_rank(seed: str, name: str) -> bytes:
    return hashlib.blake2b(
        f"{seed}\0{name}".encode("utf-8"),
        digest_size=8,
        person=b"wa-sample-v1",
    ).digest()


def _hash_name(
    name: str,
    *,
    namespace: FeatureNamespace | int | None = None,
) -> int:
    """Hash one canonical name into its recoverable namespace."""

    resolved = _feature_namespace_for_name(name) if namespace is None else _coerce_namespace(namespace)
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest()
    payload = int.from_bytes(digest, "big") & FEATURE_NAMESPACE_MASK
    return (int(resolved) << FEATURE_NAMESPACE_SHIFT) | payload


def _feature_namespace_for_name(name: str) -> FeatureNamespace:
    if name.startswith("anchor_") and not name.startswith(
        ("anchor_present=", "anchor_length=", "anchor_token_count=")
    ):
        return FeatureNamespace.ANCHOR
    if name.startswith("context_left_"):
        return FeatureNamespace.CONTEXT_LEFT
    if name.startswith("context_right_"):
        return FeatureNamespace.CONTEXT_RIGHT
    if name.startswith("context_") and not name.startswith(
        ("context_present=", "context_length=", "context_token_count=")
    ):
        return FeatureNamespace.CONTEXT
    if name.startswith("matched="):
        return FeatureNamespace.LEXICON
    if name.startswith("region=") and "|" in name:
        return FeatureNamespace.INTERACTION
    return FeatureNamespace.STRUCTURE


def _coerce_namespace(value: FeatureNamespace | int) -> FeatureNamespace:
    if isinstance(value, bool):
        raise ValueError("feature namespace must be between 0 and 7")
    try:
        return FeatureNamespace(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("feature namespace must be between 0 and 7") from exc


def _count_bucket(value: int) -> str:
    if value <= 0:
        return "0"
    if value == 1:
        return "1"
    if value <= 3:
        return "2-3"
    if value <= 7:
        return "4-7"
    if value <= 15:
        return "8-15"
    return "16+"


def _score_bucket(value: int) -> str:
    if value <= 0:
        return "0"
    if value < 20:
        return "1-19"
    if value < 40:
        return "20-39"
    if value < 60:
        return "40-59"
    if value < 80:
        return "60-79"
    return "80+"


__all__ = [
    "FEATURE_NAMESPACE_BITS",
    "FEATURE_NAMESPACE_MASK",
    "FEATURE_NAMESPACE_SHIFT",
    "FEATURE_NAMESPACE_SIZE",
    "HASH_DIM",
    "FeatureNamespace",
    "feature_namespace",
    "hashed_feature_vector",
    "partition_feature_vector",
]
