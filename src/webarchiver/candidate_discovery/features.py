from __future__ import annotations

import hashlib

from webarchiver.candidate_discovery.types import SparseFeatureVector, UrlCandidate
from webarchiver.scoring.link_context import LinkDomContext, text_length_bucket
from webarchiver.scoring.text_tokens import text_tokens


HASH_DIM = 2**22
_TEXT_TOKENS_PER_CHANNEL = 8


def hashed_feature_vector(candidate: UrlCandidate, *, source_page_score: int = 0) -> SparseFeatureVector:
    dom = candidate.dom or LinkDomContext()
    anchor_tokens = text_tokens(candidate.anchor_text)
    context_tokens = text_tokens(candidate.surrounding_text)
    names = {
        f"dom_region={dom.region}",
        f"dom_path={'/'.join(dom.tag_path) if dom.tag_path else 'unknown'}",
        f"container_tag={dom.container_tag}",
        f"link_position={dom.link_position}",
        f"container_link_count={dom.link_count_bucket}",
        f"container_text_length={dom.container_text_length_bucket}",
        f"source_topic_bucket={_score_bucket(source_page_score)}",
        f"anchor_present={bool(candidate.anchor_text)}",
        f"anchor_length={text_length_bucket(len(candidate.anchor_text or ''))}",
        f"anchor_token_count={_count_bucket(len(anchor_tokens))}",
        f"context_present={bool(candidate.surrounding_text)}",
        f"context_length={text_length_bucket(len(candidate.surrounding_text or ''))}",
        f"context_token_count={_count_bucket(len(context_tokens))}",
    }
    names.update(f"anchor_token={token}" for token in anchor_tokens[:_TEXT_TOKENS_PER_CHANNEL])
    names.update(f"context_token={token}" for token in context_tokens[:_TEXT_TOKENS_PER_CHANNEL])
    names.update(
        f"matched={signal}"
        for signal in candidate.score.feature_log.get("matched_signals", [])
        if isinstance(signal, str)
    )
    return tuple(sorted({_hash_name(name) for name in names}))


def _hash_name(name: str) -> int:
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % HASH_DIM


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
