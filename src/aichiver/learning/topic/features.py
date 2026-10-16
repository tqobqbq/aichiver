"""Versioned, bounded page features built only from page content.

The page model deliberately has no URL or mutable frontier-state input.  A
label writer can therefore encode this value before applying the label's
operational score projection and later rebuild the page head from the exact
same immutable ``X``.
"""

from __future__ import annotations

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
from aichiver.keyword_matcher import (
    MAX_MATCHER_TERMS as PAGE_MAX_INPUT_KEYWORDS,
    KeywordMatcherSnapshot,
)
from aichiver.learning.feature_keys import (
    FEATURE_INDEX_LIMIT,
    FEATURE_KEY_MAX_VALUE_BYTES,
    PAGE_FEATURE_FAMILY,
    decode_feature_key,
    encode_feature_key,
    feature_index_size,
)
from aichiver.learning.topic.term_tokens import (
    MAX_TERM_CODEPOINTS as PAGE_MAX_KEYWORD_CHARS,
)


PAGE_FEATURE_SCHEMA_VERSION = 2
PAGE_FEATURE_TOKENIZER_VERSION = "nfkc-casefold-uax29-v1"
PAGE_FEATURE_INDEX_LIMIT = FEATURE_INDEX_LIMIT

PAGE_MAX_DOCUMENT_CHARS = 262_144
PAGE_MAX_READABLE_CHARS = 65_536
PAGE_MAX_TOKENS = 4_096
PAGE_MAX_FEATURES = 896
PAGE_MAX_KEYWORDS_PER_KIND = 256
PAGE_MIN_LABEL_TEXT_CHARS = 40
PAGE_MIN_LABEL_TOKENS = 5

_MAX_TEXT_TOKEN_FEATURES = 256
_MAX_TEXT_BIGRAM_FEATURES = 192
_MAX_NO_SPACE_NGRAM_FEATURES = 128
_MAX_KEYWORD_FEATURES_PER_KIND = 96
_MAX_DOM_TEXT_FEATURES = 64
_MAX_DOM_REGION_FEATURES = 32
_MAX_LAYOUT_FEATURES = 32
_MAX_DOM_TEXT_CHARS_PER_FIELD = 1_024
_MAX_REGION_COUNT = 65_535

_BLOB_MAGIC = b"APFV"
_BLOB_TRUNCATED = 1
_BLOB_HEADER = struct.Struct(">4sHHIIH")
_BLOB_INDEX_LENGTH = struct.Struct(">H")

PageKeywordKind = Literal["approved", "negative"]


class PageFeatureChannel(IntEnum):
    """Stable channel codes encoded directly in each page feature key."""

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
        "identity": "reversible-utf8-frame-v1",
        "feature_index_limit": PAGE_FEATURE_INDEX_LIMIT,
        "max_feature_value_bytes": FEATURE_KEY_MAX_VALUE_BYTES,
        "max_document_chars": PAGE_MAX_DOCUMENT_CHARS,
        "max_readable_chars": PAGE_MAX_READABLE_CHARS,
        "max_tokens": PAGE_MAX_TOKENS,
        "max_features": PAGE_MAX_FEATURES,
        "max_input_keywords": PAGE_MAX_INPUT_KEYWORDS,
        "max_keyword_matches_per_kind": PAGE_MAX_KEYWORDS_PER_KIND,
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


@dataclass(frozen=True, slots=True)
class PageFeatureVector:
    """Immutable reversible page ``X`` suitable for persistence and rebuild."""

    schema_version: int
    indices: tuple[int, ...]
    readable_char_count: int
    token_count: int
    truncated: bool

    @property
    def has_sufficient_label_evidence(self) -> bool:
        return (
            self.readable_char_count >= PAGE_MIN_LABEL_TEXT_CHARS
            and self.token_count >= PAGE_MIN_LABEL_TOKENS
        )

@dataclass(frozen=True, slots=True)
class PageFeatureExtraction:
    """One bounded observation shared by label providers and immutable ``X``."""

    vector: PageFeatureVector
    readable_text: str
    keyword_matches: tuple[PageKeywordMatch, ...]
    dom: PageDomEvidence


def extract_page_features(
    document: str,
    *,
    approved_terms: Iterable[str] = (),
    negative_terms: Iterable[str] = (),
) -> PageFeatureExtraction:
    """Extract a bounded page observation without consulting URL/state facts."""

    approved = _bounded_terms(approved_terms, label="approved_terms")
    negative = _bounded_terms(negative_terms, label="negative_terms")
    if len(approved) + len(negative) > PAGE_MAX_INPUT_KEYWORDS:
        raise ValueError("keyword vocabulary exceeds its term-count bound")

    bounded_document = document[:PAGE_MAX_DOCUMENT_CHARS]
    document_truncated = len(document) > len(bounded_document)
    raw_readable, signal = readable_text_and_signal(bounded_document)
    readable = normalize_text(raw_readable)
    readable_text = readable[:PAGE_MAX_READABLE_CHARS].strip()
    readable_truncated = len(readable) > len(readable_text)
    all_words = lexical_words(readable_text)
    words = all_words[:PAGE_MAX_TOKENS]
    token_truncated = len(all_words) > len(words)

    keyword_matches, keyword_truncated = _keyword_matches(readable_text, approved, negative)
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
            or keyword_truncated
            or feature_truncated
        ),
    )
    return PageFeatureExtraction(
        vector=vector,
        readable_text=readable_text,
        keyword_matches=keyword_matches,
        dom=dom,
    )


def extract_vocabulary_page_features(
    document: str,
    vocabulary: KeywordMatcherSnapshot | None,
) -> PageFeatureExtraction:
    """Extract page features under the published topic vocabulary.

    Review labels and crawl-time predictions share this mapping, so the page
    head trains and serves on the same ``X``. Primary names count as approved
    keywords; without a vocabulary there are no keyword features.
    """

    if vocabulary is None:
        return extract_page_features(document)
    return extract_page_features(
        document,
        approved_terms=(*vocabulary.primary_terms, *vocabulary.approved_terms),
        negative_terms=vocabulary.negative_terms,
    )


def encode_page_feature_vector(vector: PageFeatureVector) -> bytes:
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
        raw = index.to_bytes(feature_index_size(index), "big")
        blob += _BLOB_INDEX_LENGTH.pack(len(raw))
        blob += raw
    return bytes(blob)


def decode_page_feature_vector(blob: bytes) -> PageFeatureVector:
    magic, schema_version, flags, char_count, token_count, feature_count = _BLOB_HEADER.unpack_from(blob)
    if magic != _BLOB_MAGIC or schema_version != PAGE_FEATURE_SCHEMA_VERSION:
        raise ValueError("unsupported page feature blob")
    offset = _BLOB_HEADER.size
    indices = []
    for _index in range(feature_count):
        (size,) = _BLOB_INDEX_LENGTH.unpack_from(blob, offset)
        offset += _BLOB_INDEX_LENGTH.size
        indices.append(int.from_bytes(blob[offset : offset + size], "big"))
        offset += size
    return PageFeatureVector(
        schema_version=schema_version,
        indices=tuple(indices),
        readable_char_count=char_count,
        token_count=token_count,
        truncated=bool(flags & _BLOB_TRUNCATED),
    )


def page_feature_channel(index: int) -> PageFeatureChannel:
    """The channel of a generated page feature; other families never alias one."""
    decoded = decode_feature_key(index)
    if decoded is None or decoded.family != PAGE_FEATURE_FAMILY:
        raise ValueError("page feature index is not a generated page feature")
    return PageFeatureChannel(decoded.channel)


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
            _feature_index(PageFeatureChannel.TEXT_TOKEN, word.value),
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
            _feature_index(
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
                    _feature_index(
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
                _feature_index(channel, value),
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
                    _feature_index(PageFeatureChannel.DOM_TEXT, f"{field}\0{word.value}"),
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
                _feature_index(
                    PageFeatureChannel.DOM_REGION,
                    f"{region}\0{_count_bucket(count)}",
                ),
                _MAX_DOM_REGION_FEATURES,
            )
    if dom.language:
        _add_feature(
            channels[PageFeatureChannel.DOM_REGION],
            _feature_index(PageFeatureChannel.DOM_REGION, f"language\0{dom.language}"),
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
            _feature_index(PageFeatureChannel.LAYOUT, value),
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
) -> tuple[tuple[PageKeywordMatch, ...], bool]:
    counts = term_occurrence_counts(readable_text, (*approved, *negative))
    matches: list[PageKeywordMatch] = []
    truncated = False
    for kind, terms in (("approved", approved), ("negative", negative)):
        matched = sorted(term for term in terms if counts.get(term, 0) > 0)
        truncated |= len(matched) > PAGE_MAX_KEYWORDS_PER_KIND
        matches.extend(
            PageKeywordMatch(term=term, kind=kind, occurrences=counts[term])
            for term in matched[:PAGE_MAX_KEYWORDS_PER_KIND]
        )
    return tuple(matches), truncated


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
        if len(terms) > PAGE_MAX_INPUT_KEYWORDS:
            raise ValueError(f"{label} exceeds its term-count bound")
    return tuple(terms)


def _dom_evidence(document: str, signal: dict[str, object]) -> PageDomEvidence:
    parser = _RegionCounter()
    parser.feed(document)
    parser.close()
    return PageDomEvidence(
        is_probably_readable=signal["is_probably_readable"],
        paragraph_count=signal["paragraph_count"],
        content_block_count=signal["content_block_count"],
        candidate_content_block_count=signal.get("text_block_density_profile", {}).get("candidate_content_block_count", 0),
        template_noise_ratio=signal["template_noise_ratio"],
        region_counts=tuple(sorted(parser.counts.items())),
        language=signal.get("derived_metadata", {}).get("language"),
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


def _feature_index(channel: PageFeatureChannel, value: str) -> int | None:
    try:
        return encode_feature_key(
            family=PAGE_FEATURE_FAMILY,
            channel=int(channel),
            value=value,
        )
    except ValueError:
        return None


def _add_feature(target: set[int], index: int | None, limit: int) -> bool:
    if index is None:
        return True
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


__all__ = [
    "PAGE_FEATURE_INDEX_LIMIT",
    "PAGE_FEATURE_SCHEMA",
    "PAGE_FEATURE_SCHEMA_VERSION",
    "PAGE_FEATURE_TOKENIZER_VERSION",
    "PAGE_MAX_DOCUMENT_CHARS",
    "PAGE_MAX_FEATURES",
    "PAGE_MAX_INPUT_KEYWORDS",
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
    "extract_page_features",
    "extract_vocabulary_page_features",
    "page_feature_channel",
]
