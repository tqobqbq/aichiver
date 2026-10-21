"""Explicit HTTP entity decompression, separate from capture and character decoding."""

from __future__ import annotations

import gzip
import zlib

import brotli
import zstandard


class ContentDecodingError(ValueError):
    """The declared HTTP Content-Encoding cannot decode the retained entity."""


def decode_http_body(body: bytes, content_encoding: str | None) -> bytes:
    """Decode a copy of an entity; never mutate or guess around a broken encoding.

    Transport framing has already been removed by the HTTP client. Encodings
    are undone in reverse application order, before any character decoding.
    """
    if not body or not content_encoding:
        return body
    for coding in reversed(content_encoding.split(",")):
        coding = coding.strip().casefold()
        try:
            if coding == "identity":
                continue
            if coding in {"gzip", "x-gzip"}:
                body = gzip.decompress(body)
            elif coding == "deflate":
                try:
                    body = zlib.decompress(body)
                except zlib.error:
                    # Deployed HTTP servers also use unwrapped DEFLATE.
                    body = zlib.decompress(body, -zlib.MAX_WBITS)
            elif coding == "br":
                body = brotli.decompress(body)
            elif coding == "zstd":
                body = _decode_zstd(body)
            else:
                raise ContentDecodingError(f"unsupported HTTP Content-Encoding: {coding!r}")
        except (OSError, EOFError, zlib.error, brotli.error, zstandard.ZstdError) as exc:
            raise ContentDecodingError(f"invalid HTTP {coding} entity: {exc}") from exc
    return body


def _decode_zstd(body: bytes) -> bytes:
    chunks = []
    while body:
        decoder = zstandard.ZstdDecompressor().decompressobj()
        chunks.append(decoder.decompress(body))
        if not decoder.eof:
            raise ContentDecodingError("incomplete HTTP zstd entity")
        body = decoder.unused_data
    return b"".join(chunks)
