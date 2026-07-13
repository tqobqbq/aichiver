from __future__ import annotations

import hashlib
import math
import re
from urllib.parse import parse_qsl, urlsplit

from webarchiver.candidate_discovery.types import SparseFeatureVector, UrlCandidate
from webarchiver.scheduler.domain_identity import extract_apex_domain


HASH_DIM = 2**22
_TEXT_TOKENS_PER_CHANNEL = 8


def hashed_feature_vector(candidate: UrlCandidate, *, source_page_score: int = 0) -> SparseFeatureVector:
    parts = urlsplit(candidate.url)
    path = parts.path or "/"
    query_keys = sorted({key.lower() for key, _value in parse_qsl(parts.query, keep_blank_values=True)})
    names = {
        f"scheme={parts.scheme.lower()}",
        f"dom_region={candidate.dom_region or 'unknown'}",
        f"source_attr={candidate.source_attr}",
        f"path_depth={_bucket(path.count('/'))}",
        f"query_key_count={_bucket(len(query_keys))}",
        f"source_topic_bucket={_bucket(source_page_score // 10)}",
    }
    suffix = _suffix(path)
    if suffix:
        names.add(f"suffix={suffix}")
    apex = extract_apex_domain(candidate.url)
    if apex:
        names.add(f"apex={apex}")
    names.update(f"path_token={token}" for token in _path_tokens(path)[:12])
    names.update(f"query_key={key}" for key in query_keys[:12])
    # Feature-name prefix doubles as the occurrence channel: the same word in
    # anchor vs title vs path hashes to distinct ids and learns its own weight.
    names.update(f"anchor_token={token}" for token in _text_tokens(candidate.anchor_text))
    names.update(f"context_token={token}" for token in _text_tokens(candidate.surrounding_text))
    names.update(f"title_token={token}" for token in _text_tokens(candidate.title_text))
    names.update(f"penalty={reason}" for reason in candidate.penalty_reasons)
    names.update(
        f"matched={signal}"
        for signal in candidate.score.feature_log.get("matched_signals", [])
        if isinstance(signal, str)
    )
    return tuple(sorted({_hash_name(name) for name in names}))


def _hash_name(name: str) -> int:
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % HASH_DIM


def _path_tokens(path: str) -> list[str]:
    return [token for token in re.split(r"[\W_]+", path.lower()) if token]


def _text_tokens(text: str | None) -> list[str]:
    if not text:
        return []
    tokens = [token for token in re.split(r"[\W_]+", text.casefold()) if token]
    return tokens[:_TEXT_TOKENS_PER_CHANNEL]


def _suffix(path: str) -> str | None:
    leaf = path.rsplit("/", 1)[-1]
    if "." not in leaf:
        return None
    suffix = "." + leaf.rsplit(".", 1)[-1].lower()
    return suffix if len(suffix) <= 12 else None


def _bucket(value: int) -> str:
    if value <= 0:
        return "0"
    if value == 1:
        return "1"
    power = int(math.log2(value))
    return f"2^{power}"
