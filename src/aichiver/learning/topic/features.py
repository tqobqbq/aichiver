"""Versioned, bounded page features built only from page content.

The page model deliberately has no URL or mutable frontier-state input.  A
label writer can therefore encode this value before applying the label's
operational score projection and later rebuild the page head from the exact
same immutable ``X``.
"""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass
from enum import IntEnum
from html.parser import HTMLParser
from types import MappingProxyType
from typing import Iterable, Literal

from aichiver.extract.primitives.lexical import (
    grapheme_clusters,
    lexical_words,
    normalize_text,
    term_occurrence_counts,
)
from aichiver.extract.readable_text import readable_text_and_signal


PAGE_FEATURE_SCHEMA_VERSION = 1
PAGE_FEATURE_TOKENIZER_VERSION = "nfkc-casefold-uax29-v1"
PAGE_FEATURE_HASH_DIM = 1 << 22
PAGE_FEATURE_CHANNEL_BITS = 3
PAGE_FEATURE_CHANNEL_SHIFT = 22 - PAGE_FEATURE_CHANNEL_BITS
PAGE_FEATURE_CHANNEL_SIZE = 1 << PAGE_FEATURE_CHANNEL_SHIFT

PAGE_MAX_DOCUMENT_CHARS = 262_144
PAGE_MAX_READABLE_CHARS = 65_536
PAGE_MAX_TOKENS = 4_096
PAGE_MAX_FEATURES = 4_096
PAGE_MAX_KEYWORDS_PER_KIND = 256
PAGE_MAX_KEYWORD_CHARS = 160
PAGE_MIN_LABEL_TEXT_CHARS = 40
PAGE_MIN_LABEL_TOKENS = 5

_MAX_TEXT_TOKEN_FEATURES = 1_536
_MAX_TEXT_BIGRAM_FEATURES = 1_024
_MAX_NO_SPACE_NGRAM_FEATURES = 512
_MAX_KEYWORD_FEATURES_PER_KIND = 384
_MAX_DOM_TEXT_FEATURES = 128
_MAX_DOM_REGION_FEATURES = 32
_MAX_LAYOUT_FEATURES = 32
_MAX_DOM_TEXT_CHARS_PER_FIELD = 1_024
_MAX_REGION_COUNT = 65_535

_BLOB_MAGIC = b"APFV"
_BLOB_TRUNCATED = 1
_BLOB_KNOWN_FLAGS = _BLOB_TRUNCATED
_BLOB_HEADER = struct.Struct(">4sHHIIH")
_BLOB_INDEX = struct.Struct(">I")
PAGE_MAX_FEATURE_BLOB_BYTES = _BLOB_HEADER.size + PAGE_MAX_FEATURES * _BLOB_INDEX.size

PageKeywordKind = Literal["approved", "negative"]


class PageFeatureChannel(IntEnum):
    """Disjoint hash namespaces for one persisted page-feature schema."""

    TEXT_TOKEN = 0
    TEXT_BIGRAM = 1
    NO_SPACE_NGRAM = 2
    APPROVED_TERM = 3
    NEGATIVE_TERM = 4
    DOM_TEXT = 5
    DOM_REGION = 6
    LAYOUT = 7


PAGE_FEATURE_SCHEMA = MappingProxyType(
    {
        "version": PAGE_FEATURE_SCHEMA_VERSION,
        "tokenizer": PAGE_FEATURE_TOKENIZER_VERSION,
        "hash": "blake2s-32-page-channel-v1",
        "hash_dim": PAGE_FEATURE_HASH_DIM,
        "max_document_chars": PAGE_MAX_DOCUMENT_CHARS,
        "max_readable_chars": PAGE_MAX_READABLE_CHARS,
        "max_tokens": PAGE_MAX_TOKENS,
        "max_features": PAGE_MAX_FEATURES,
        "max_keywords_per_kind": PAGE_MAX_KEYWORDS_PER_KIND,
        "max_keyword_chars": PAGE_MAX_KEYWORD_CHARS,
        "max_dom_text_chars_per_field": _MAX_DOM_TEXT_CHARS_PER_FIELD,
        "max_region_count": _MAX_REGION_COUNT,
        "channel_budgets": (
            (PageFeatureChannel.TEXT_TOKEN.name.lower(), _MAX_TEXT_TOKEN_FEATURES),
            (
                PageFeatureChannel.TEXT_BIGRAM.name.lower(),
                _MAX_TEXT_BIGRAM_FEATURES,
            ),
            (
                PageFeatureChannel.NO_SPACE_NGRAM.name.lower(),
                _MAX_NO_SPACE_NGRAM_FEATURES,
            ),
            (
                PageFeatureChannel.APPROVED_TERM.name.lower(),
                _MAX_KEYWORD_FEATURES_PER_KIND,
            ),
            (
                PageFeatureChannel.NEGATIVE_TERM.name.lower(),
                _MAX_KEYWORD_FEATURES_PER_KIND,
            ),
            (PageFeatureChannel.DOM_TEXT.name.lower(), _MAX_DOM_TEXT_FEATURES),
            (PageFeatureChannel.DOM_REGION.name.lower(), _MAX_DOM_REGION_FEATURES),
            (PageFeatureChannel.LAYOUT.name.lower(), _MAX_LAYOUT_FEATURES),
        ),
    }
)


@dataclass(frozen=True, slots=True)
class PageKeywordMatch:
    term: str
    kind: PageKeywordKind
    occurrences: int

    def __post_init__(self) -> None:
        if not isinstance(self.term, str) or not self.term:
            raise ValueError("keyword term must be a non-empty normalized string")
        if len(self.term) > PAGE_MAX_KEYWORD_CHARS:
            raise ValueError("keyword term exceeds the page-feature bound")
        if self.kind not in {"approved", "negative"}:
            raise ValueError("keyword kind must be approved or negative")
        if (
            isinstance(self.occurrences, bool)
            or not isinstance(self.occurrences, int)
            or self.occurrences < 1
        ):
            raise ValueError("keyword occurrences must be a positive integer")


@dataclass(frozen=True, slots=True)
class PageDomEvidence:
    """Small review/provider projection; it contains no raw DOM or attributes."""

    is_probably_readable: bool
    paragraph_count: int
    content_block_count: int
    candidate_content_block_count: int
    template_noise_ratio: float
    region_counts: tuple[tuple[str, int], ...]
    language: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.is_probably_readable, bool):
            raise TypeError("is_probably_readable must be a boolean")
        for name in (
            "paragraph_count",
            "content_block_count",
            "candidate_content_block_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            isinstance(self.template_noise_ratio, bool)
            or not isinstance(self.template_noise_ratio, (int, float))
            or not math.isfinite(float(self.template_noise_ratio))
            or not 0.0 <= float(self.template_noise_ratio) <= 1.0
        ):
            raise ValueError("template_noise_ratio must be finite and in 0..1")
        if not isinstance(self.region_counts, tuple):
            raise TypeError("region_counts must be a tuple")
        previous = ""
        for region, count in self.region_counts:
            if region not in _RegionCounter.TRACKED_TAGS or region <= previous:
                raise ValueError("region_counts must be unique and sorted")
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or not 0 <= count <= _MAX_REGION_COUNT
            ):
                raise ValueError("DOM region count is outside its bound")
            previous = region
        if self.language is not None and (
            not isinstance(self.language, str)
            or not self.language
            or len(self.language) > 32
        ):
            raise ValueError("language must be a short non-empty tag when present")


@dataclass(frozen=True, slots=True)
class PageFeatureVector:
    """Immutable hashed page ``X`` suitable for persistence and model rebuild."""

    schema_version: int
    indices: tuple[int, ...]
    readable_char_count: int
    token_count: int
    truncated: bool

    def __post_init__(self) -> None:
        if self.schema_version != PAGE_FEATURE_SCHEMA_VERSION:
            raise ValueError(
                f"page feature schema must be {PAGE_FEATURE_SCHEMA_VERSION}"
            )
        if not isinstance(self.indices, tuple):
            raise TypeError("page feature indices must be a tuple")
        if len(self.indices) > PAGE_MAX_FEATURES:
            raise ValueError("page feature count exceeds its bound")
        previous = -1
        for index in self.indices:
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not 0 <= index < PAGE_FEATURE_HASH_DIM
            ):
                raise ValueError("page feature index is outside the hash space")
            if index <= previous:
                raise ValueError("page feature indices must be unique and sorted")
            previous = index
        if (
            isinstance(self.readable_char_count, bool)
            or not isinstance(self.readable_char_count, int)
            or not 0 <= self.readable_char_count <= PAGE_MAX_READABLE_CHARS
        ):
            raise ValueError("readable_char_count is outside its bound")
        if (
            isinstance(self.token_count, bool)
            or not isinstance(self.token_count, int)
            or not 0 <= self.token_count <= PAGE_MAX_READABLE_CHARS
        ):
            raise ValueError("token_count is outside its bound")
        if not isinstance(self.truncated, bool):
            raise TypeError("truncated must be a boolean")

    @property
    def has_sufficient_label_evidence(self) -> bool:
        return (
            self.readable_char_count >= PAGE_MIN_LABEL_TEXT_CHARS
            and self.token_count >= PAGE_MIN_LABEL_TOKENS
        )

    @property
    def channel_counts(self) -> tuple[tuple[PageFeatureChannel, int], ...]:
        counts = {channel: 0 for channel in PageFeatureChannel}
        for index in self.indices:
            counts[page_feature_channel(index)] += 1
        return tuple((channel, counts[channel]) for channel in PageFeatureChannel)


@dataclass(frozen=True, slots=True)
class PageFeatureExtraction:
    """One bounded observation shared by label providers and immutable ``X``."""

    vector: PageFeatureVector
    readable_text: str
    keyword_matches: tuple[PageKeywordMatch, ...]
    dom: PageDomEvidence

    def __post_init__(self) -> None:
        if not isinstance(self.vector, PageFeatureVector):
            raise TypeError("vector must be a PageFeatureVector")
        if not isinstance(self.readable_text, str):
            raise TypeError("readable_text must be a string")
        if len(self.readable_text) > PAGE_MAX_READABLE_CHARS:
            raise ValueError("readable_text exceeds its bound")
        if not isinstance(self.keyword_matches, tuple) or not all(
            isinstance(item, PageKeywordMatch) for item in self.keyword_matches
        ):
            raise TypeError("keyword_matches must contain PageKeywordMatch values")
        if len(self.keyword_matches) > PAGE_MAX_KEYWORDS_PER_KIND * 2:
            raise ValueError("keyword_matches exceed their bound")
        if not isinstance(self.dom, PageDomEvidence):
            raise TypeError("dom must be PageDomEvidence")


def extract_page_features(
    document: str,
    *,
    approved_terms: Iterable[str] = (),
    negative_terms: Iterable[str] = (),
) -> PageFeatureExtraction:
    """Extract a bounded page observation without consulting URL/state facts."""

    if not isinstance(document, str):
        raise TypeError("document must be a string")
    approved = _bounded_terms(approved_terms, label="approved_terms")
    negative = _bounded_terms(negative_terms, label="negative_terms")

    bounded_document = document[:PAGE_MAX_DOCUMENT_CHARS]
    document_truncated = len(document) > len(bounded_document)
    raw_readable, signal = readable_text_and_signal(bounded_document)
    readable = normalize_text(raw_readable)
    readable_text = readable[:PAGE_MAX_READABLE_CHARS].strip()
    readable_truncated = len(readable) > len(readable_text)
    all_words = lexical_words(readable_text)
    words = all_words[:PAGE_MAX_TOKENS]
    token_truncated = len(all_words) > len(words)

    keyword_matches = _keyword_matches(readable_text, approved, negative)
    dom = _dom_evidence(bounded_document, signal)
    indices, feature_truncated = _feature_indices(
        readable_text,
        words,
        keyword_matches,
        signal,
        dom,
    )
    vector = PageFeatureVector(
        schema_version=PAGE_FEATURE_SCHEMA_VERSION,
        indices=indices,
        readable_char_count=len(readable_text),
        token_count=len(all_words),
        truncated=(
            document_truncated
            or readable_truncated
            or token_truncated
            or feature_truncated
        ),
    )
    return PageFeatureExtraction(
        vector=vector,
        readable_text=readable_text,
        keyword_matches=keyword_matches,
        dom=dom,
    )


def extract_page_feature_vector(
    document: str,
    *,
    approved_terms: Iterable[str] = (),
    negative_terms: Iterable[str] = (),
) -> PageFeatureVector:
    return extract_page_features(
        document,
        approved_terms=approved_terms,
        negative_terms=negative_terms,
    ).vector


def encode_page_feature_vector(vector: PageFeatureVector) -> bytes:
    if not isinstance(vector, PageFeatureVector):
        raise TypeError("vector must be a PageFeatureVector")
    flags = _BLOB_TRUNCATED if vector.truncated else 0
    blob = bytearray(
        _BLOB_HEADER.pack(
            _BLOB_MAGIC,
            vector.schema_version,
            flags,
            vector.readable_char_count,
            vector.token_count,
            len(vector.indices),
        )
    )
    for index in vector.indices:
        blob += _BLOB_INDEX.pack(index)
    return bytes(blob)


def decode_page_feature_vector(blob: bytes) -> PageFeatureVector:
    if not isinstance(blob, bytes):
        raise TypeError("page feature blob must be bytes")
    if not _BLOB_HEADER.size <= len(blob) <= PAGE_MAX_FEATURE_BLOB_BYTES:
        raise ValueError("page feature blob length is outside its bound")
    magic, schema_version, flags, char_count, token_count, feature_count = (
        _BLOB_HEADER.unpack_from(blob)
    )
    if magic != _BLOB_MAGIC:
        raise ValueError("invalid page feature blob magic")
    if schema_version != PAGE_FEATURE_SCHEMA_VERSION:
        raise ValueError("unsupported page feature schema")
    if flags & ~_BLOB_KNOWN_FLAGS:
        raise ValueError("page feature blob has unknown flags")
    expected_length = _BLOB_HEADER.size + feature_count * _BLOB_INDEX.size
    if feature_count > PAGE_MAX_FEATURES or len(blob) != expected_length:
        raise ValueError("page feature blob has an invalid feature count")
    indices = tuple(
        _BLOB_INDEX.unpack_from(blob, offset)[0]
        for offset in range(_BLOB_HEADER.size, len(blob), _BLOB_INDEX.size)
    )
    return PageFeatureVector(
        schema_version=schema_version,
        indices=indices,
        readable_char_count=char_count,
        token_count=token_count,
        truncated=bool(flags & _BLOB_TRUNCATED),
    )


def page_feature_channel(index: int) -> PageFeatureChannel:
    if isinstance(index, bool) or not isinstance(index, int):
        raise TypeError("page feature index must be an integer")
    if not 0 <= index < PAGE_FEATURE_HASH_DIM:
        raise ValueError("page feature index is outside the hash space")
    return PageFeatureChannel(index >> PAGE_FEATURE_CHANNEL_SHIFT)


def _feature_indices(
    readable_text: str,
    words,
    keyword_matches: tuple[PageKeywordMatch, ...],
    signal: dict[str, object],
    dom: PageDomEvidence,
) -> tuple[tuple[int, ...], bool]:
    channels = {channel: set() for channel in PageFeatureChannel}
    truncated = False

    for word in words:
        if not _add_feature(
            channels[PageFeatureChannel.TEXT_TOKEN],
            _hash_feature(PageFeatureChannel.TEXT_TOKEN, word.value),
            _MAX_TEXT_TOKEN_FEATURES,
        ):
            truncated = True
            break

    for left, right in zip(words, words[1:]):
        gap = readable_text[left.end : right.start]
        if not gap or not all(char.isspace() for char in gap):
            continue
        if not _add_feature(
            channels[PageFeatureChannel.TEXT_BIGRAM],
            _hash_feature(
                PageFeatureChannel.TEXT_BIGRAM,
                f"{left.value}\0{right.value}",
            ),
            _MAX_TEXT_BIGRAM_FEATURES,
        ):
            truncated = True
            break

    no_space_full = False
    for word in words:
        if not word.no_space:
            continue
        clusters = grapheme_clusters(word.value)
        for size in (2, 3, 4):
            if len(clusters) < size:
                break
            for start in range(len(clusters) - size + 1):
                if not _add_feature(
                    channels[PageFeatureChannel.NO_SPACE_NGRAM],
                    _hash_feature(
                        PageFeatureChannel.NO_SPACE_NGRAM,
                        "".join(clusters[start : start + size]),
                    ),
                    _MAX_NO_SPACE_NGRAM_FEATURES,
                ):
                    no_space_full = True
                    truncated = True
                    break
            if no_space_full:
                break
        if no_space_full:
            break

    for match in keyword_matches:
        channel = (
            PageFeatureChannel.APPROVED_TERM
            if match.kind == "approved"
            else PageFeatureChannel.NEGATIVE_TERM
        )
        target = channels[channel]
        for value in (match.term, f"{match.term}\0count={_count_bucket(match.occurrences)}"):
            if not _add_feature(
                target,
                _hash_feature(channel, value),
                _MAX_KEYWORD_FEATURES_PER_KIND,
            ):
                truncated = True
                break

    derived = signal.get("derived_metadata")
    if isinstance(derived, dict):
        dom_text_full = False
        for field in ("document_title", "leading_heading", "description"):
            value = derived.get(field)
            if not isinstance(value, str):
                continue
            for word in lexical_words(value[:_MAX_DOM_TEXT_CHARS_PER_FIELD]):
                if not _add_feature(
                    channels[PageFeatureChannel.DOM_TEXT],
                    _hash_feature(PageFeatureChannel.DOM_TEXT, f"{field}\0{word.value}"),
                    _MAX_DOM_TEXT_FEATURES,
                ):
                    dom_text_full = True
                    truncated = True
                    break
            if dom_text_full:
                break

    for region, count in dom.region_counts:
        if count:
            _add_feature(
                channels[PageFeatureChannel.DOM_REGION],
                _hash_feature(
                    PageFeatureChannel.DOM_REGION,
                    f"{region}\0{_count_bucket(count)}",
                ),
                _MAX_DOM_REGION_FEATURES,
            )
    if dom.language:
        _add_feature(
            channels[PageFeatureChannel.DOM_REGION],
            _hash_feature(PageFeatureChannel.DOM_REGION, f"language\0{dom.language}"),
            _MAX_DOM_REGION_FEATURES,
        )

    layout_values = (
        f"readable={int(dom.is_probably_readable)}",
        f"chars={_magnitude_bucket(len(readable_text))}",
        f"tokens={_magnitude_bucket(len(words))}",
        f"paragraphs={_magnitude_bucket(dom.paragraph_count)}",
        f"blocks={_magnitude_bucket(dom.content_block_count)}",
        f"candidate_blocks={_magnitude_bucket(dom.candidate_content_block_count)}",
        f"template_noise={_ratio_bucket(dom.template_noise_ratio)}",
    )
    for value in layout_values:
        _add_feature(
            channels[PageFeatureChannel.LAYOUT],
            _hash_feature(PageFeatureChannel.LAYOUT, value),
            _MAX_LAYOUT_FEATURES,
        )

    indices = tuple(sorted(index for values in channels.values() for index in values))
    if len(indices) > PAGE_MAX_FEATURES:
        raise AssertionError("page feature channel budgets exceed the global bound")
    return indices, truncated


def _keyword_matches(
    readable_text: str,
    approved: tuple[str, ...],
    negative: tuple[str, ...],
) -> tuple[PageKeywordMatch, ...]:
    counts = term_occurrence_counts(readable_text, (*approved, *negative))
    matches = [
        PageKeywordMatch(term=term, kind="approved", occurrences=counts[term])
        for term in approved
        if counts.get(term, 0) > 0
    ]
    matches.extend(
        PageKeywordMatch(term=term, kind="negative", occurrences=counts[term])
        for term in negative
        if counts.get(term, 0) > 0
    )
    return tuple(matches)


def _bounded_terms(values: Iterable[str], *, label: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label} must be an iterable of strings")
    terms: dict[str, None] = {}
    for raw in values:
        if not isinstance(raw, str):
            raise TypeError(f"{label} must contain only strings")
        term = normalize_text(raw)
        if not term:
            raise ValueError(f"{label} must not contain blank terms")
        if len(term) > PAGE_MAX_KEYWORD_CHARS:
            raise ValueError(f"{label} contains a term longer than the bound")
        terms.setdefault(term, None)
        if len(terms) > PAGE_MAX_KEYWORDS_PER_KIND:
            raise ValueError(f"{label} exceeds its term-count bound")
    return tuple(terms)


def _dom_evidence(document: str, signal: dict[str, object]) -> PageDomEvidence:
    parser = _RegionCounter()
    parser.feed(document)
    parser.close()
    density = signal.get("text_block_density_profile")
    density = density if isinstance(density, dict) else {}
    derived = signal.get("derived_metadata")
    derived = derived if isinstance(derived, dict) else {}
    language = derived.get("language")
    return PageDomEvidence(
        is_probably_readable=signal.get("is_probably_readable") is True,
        paragraph_count=_nonnegative_int(signal.get("paragraph_count")),
        content_block_count=_nonnegative_int(signal.get("content_block_count")),
        candidate_content_block_count=_nonnegative_int(
            density.get("candidate_content_block_count")
        ),
        template_noise_ratio=_bounded_ratio(signal.get("template_noise_ratio")),
        region_counts=tuple(sorted(parser.counts.items())),
        language=language if isinstance(language, str) and language else None,
    )


class _RegionCounter(HTMLParser):
    TRACKED_TAGS = frozenset(
        {
            "article",
            "aside",
            "footer",
            "form",
            "header",
            "main",
            "nav",
            "ol",
            "section",
            "table",
            "ul",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.counts = {tag: 0 for tag in sorted(self.TRACKED_TAGS)}

    def handle_starttag(self, tag: str, attrs) -> None:
        del attrs
        normalized = tag.casefold()
        if normalized in self.counts:
            self.counts[normalized] = min(
                _MAX_REGION_COUNT,
                self.counts[normalized] + 1,
            )


def _hash_feature(channel: PageFeatureChannel, value: str) -> int:
    digest = hashlib.blake2s(
        value.encode("utf-8", errors="surrogatepass"),
        digest_size=4,
        person=b"aipage1",
    ).digest()
    offset = int.from_bytes(digest, "big") % PAGE_FEATURE_CHANNEL_SIZE
    return int(channel) * PAGE_FEATURE_CHANNEL_SIZE + offset


def _add_feature(target: set[int], index: int, limit: int) -> bool:
    if index in target:
        return True
    if len(target) >= limit:
        return False
    target.add(index)
    return True


def _count_bucket(value: int) -> str:
    if value <= 1:
        return "1"
    if value <= 3:
        return "2-3"
    if value <= 7:
        return "4-7"
    return "8+"


def _magnitude_bucket(value: int) -> str:
    if value <= 0:
        return "0"
    return str(1 << (value.bit_length() - 1)) + "+"


def _ratio_bucket(value: float) -> str:
    return str(min(4, int(value * 5)))


def _nonnegative_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _bounded_ratio(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    parsed = float(value)
    if not math.isfinite(parsed):
        return 0.0
    return max(0.0, min(1.0, parsed))


__all__ = [
    "PAGE_FEATURE_CHANNEL_BITS",
    "PAGE_FEATURE_CHANNEL_SHIFT",
    "PAGE_FEATURE_CHANNEL_SIZE",
    "PAGE_FEATURE_HASH_DIM",
    "PAGE_FEATURE_SCHEMA",
    "PAGE_FEATURE_SCHEMA_VERSION",
    "PAGE_FEATURE_TOKENIZER_VERSION",
    "PAGE_MAX_DOCUMENT_CHARS",
    "PAGE_MAX_FEATURE_BLOB_BYTES",
    "PAGE_MAX_FEATURES",
    "PAGE_MAX_KEYWORD_CHARS",
    "PAGE_MAX_KEYWORDS_PER_KIND",
    "PAGE_MAX_READABLE_CHARS",
    "PAGE_MAX_TOKENS",
    "PageDomEvidence",
    "PageFeatureChannel",
    "PageFeatureExtraction",
    "PageFeatureVector",
    "PageKeywordKind",
    "PageKeywordMatch",
    "decode_page_feature_vector",
    "encode_page_feature_vector",
    "extract_page_feature_vector",
    "extract_page_features",
    "page_feature_channel",
]
