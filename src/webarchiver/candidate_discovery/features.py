from __future__ import annotations

import hashlib
import math
import re
from urllib.parse import parse_qsl, urlsplit

from webarchiver.candidate_discovery.types import SparseFeatureVector, UrlCandidate


_HASH_MODULUS = 2**22


def hashed_feature_vector(candidate: UrlCandidate, *, source_page_score: int = 0) -> SparseFeatureVector:
    parts = urlsplit(candidate.url)
    path = parts.path or "/"
    query_keys = sorted({key.lower() for key, _value in parse_qsl(parts.query, keep_blank_values=True)})
    features: dict[str, float] = {
        f"scheme={parts.scheme.lower()}": 1.0,
        f"dom_region={candidate.dom_region or 'unknown'}": 1.0,
        f"source_attr={candidate.source_attr}": 1.0,
        f"path_depth={_bucket(path.count('/'))}": 1.0,
        f"query_key_count={_bucket(len(query_keys))}": 1.0,
        f"source_topic_bucket={_bucket(source_page_score // 10)}": 1.0,
    }
    suffix = _suffix(path)
    if suffix:
        features[f"suffix={suffix}"] = 1.0
    for token in _path_tokens(path)[:12]:
        features[f"path_token={token}"] = 1.0
    for key in query_keys[:12]:
        features[f"query_key={key}"] = 1.0
    for signal in candidate.score.feature_log.get("matched_signals", []):
        if isinstance(signal, str):
            features[f"matched={signal}"] = 1.0
    return {_hash_name(name): value for name, value in features.items() if value}


def _hash_name(name: str) -> int:
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % _HASH_MODULUS


def _path_tokens(path: str) -> list[str]:
    return [token for token in re.split(r"[\W_]+", path.lower()) if token]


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
