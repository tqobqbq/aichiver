"""Web character decoding of decompressed bytes, shared by all text consumers.

Encoding labels, character mappings and replacement handling come from Firefox's
encoding_rs. HTML declarations are tokenized, never searched inside arbitrary
script/comment strings. Raw archive bytes remain unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.message import Message
from io import BytesIO, TextIOWrapper
import re
from typing import Literal

from html5lib._tokenizer import HTMLTokenizer
from html5lib.constants import tokenTypes

from aichiver import _web_encoding
from aichiver.http_content_type import JAVASCRIPT_MEDIA_TYPES


EncodingSource = Literal["bom", "http", "meta", "xml", "css", "detector", "default"]
_BOMS = ((b"\xef\xbb\xbf", "UTF-8"), (b"\xff\xfe", "UTF-16LE"), (b"\xfe\xff", "UTF-16BE"))
_CHARSET = re.compile(r'''charset[\t\n\f\r ]*=[\t\n\f\r ]*(?:"([^"]*)"|'([^']*)'|([^\t\n\f\r ;]+))''', re.I | re.ASCII)
_XML_ENCODING = re.compile(br'''^<\?xml[\t\r\n ][^>]*?\bencoding[\t\r\n ]*=[\t\r\n ]*(['"])([A-Za-z][A-Za-z0-9._-]*)\1''')
_CSS_ENCODING = re.compile(br'^@charset "([\x20-\x21\x23-\x7e]+)";')
_HEAD_TAGS = {"script", "noscript", "style", "link", "meta", "object", "title", "base"}
_RAWTEXT_TAGS = {"style", "xmp", "iframe", "noembed", "noframes"}


@dataclass(frozen=True, slots=True)
class DecodedDocument:
    text: str
    encoding: str
    source: EncodingSource
    had_errors: bool


def decode_document(body: bytes, content_type: str | None) -> DecodedDocument:
    """Decode after Content-Encoding decompression, before parsing or labeling.

    BOM > valid HTTP charset > format declaration > detection/default. An
    invalid byte is replaced within the selected encoding, never by switching
    the whole document to UTF-8. Detection uses at most 64 KiB and no site,
    locale or browsing-history hints; the entire body is always decoded.
    """
    encoding, source = _select_encoding(body, content_type)
    text, used, had_errors = _web_encoding.decode(body, encoding)
    return DecodedDocument(text, used, source, had_errors)


def _select_encoding(body: bytes, content_type: str | None) -> tuple[str, EncodingSource]:
    for prefix, encoding in _BOMS:
        if body.startswith(prefix):
            return encoding, "bom"
    header = Message()
    header["content-type"] = content_type or "text/html"
    label = header.get_param("charset")
    encoding = _web_encoding.canonical_label(label) if isinstance(label, str) else None
    if encoding is not None:
        return encoding, "http"
    media_type = header.get_content_type()
    if media_type in {"application/xml", "text/xml"} or media_type.endswith("+xml"):
        # XML has its own declaration/default rules; HTML meta is irrelevant.
        if body.startswith(b"\x00<\x00?"):
            return "UTF-16BE", "xml"
        if body.startswith(b"<\x00?\x00"):
            return "UTF-16LE", "xml"
        match = _XML_ENCODING.match(body[:1024])
        if match and (encoding := _web_encoding.canonical_label(match[2].decode("ascii"))):
            return encoding, "xml"
        return "UTF-8", "default"
    if media_type == "text/css":
        match = _CSS_ENCODING.match(body[:1024])
        if match and (encoding := _web_encoding.canonical_label(match[1].decode("ascii"))):
            return ("UTF-8" if encoding.startswith("UTF-16") else encoding), "css"
        return "UTF-8", "default"
    if media_type in JAVASCRIPT_MEDIA_TYPES or media_type in {"text/plain", "application/json"}:
        return "UTF-8", "default"
    # Missing/generic MIME is possible for a response already sniffed as HTML.
    if encoding := _html_meta_encoding(body):
        return encoding, "meta"
    return _web_encoding.detect(body), "detector"


class _PrescanReader:
    """Count normalized characters without materializing a second whole page."""

    def __init__(self, stream: TextIOWrapper) -> None:
        self.stream = stream
        self.read_count = 0

    def read(self, size: int = -1) -> str:
        text = self.stream.read(size)
        self.read_count += len(text)
        return text


def _html_meta_encoding(body: bytes) -> str | None:
    # Latin-1 here only preserves ASCII markup in a byte stream. It does not
    # select the document's encoding. Scan the head (including late meta), and
    # at least the first 1024 characters even when the head has already ended.
    with TextIOWrapper(BytesIO(body), encoding="latin1", newline=None) as stream:
        reader = _PrescanReader(stream)
        tokenizer = HTMLTokenizer(reader)
        in_head = True
        for token in tokenizer:
            kind = token["type"]
            if kind in {tokenTypes["StartTag"], tokenTypes["EndTag"]}:
                name = token["name"]
                start = kind == tokenTypes["StartTag"]
                if start:
                    if name == "meta" and (encoding := _meta_encoding(token["data"])):
                        return encoding
                    if name == "script":
                        tokenizer.state = tokenizer.scriptDataState
                    elif name in {"title", "textarea"}:
                        tokenizer.state = tokenizer.rcdataState
                    elif name in _RAWTEXT_TAGS:
                        tokenizer.state = tokenizer.rawtextState
                    elif name == "plaintext":
                        return None
                if name not in _HEAD_TAGS and not (start and name in {"html", "head"}):
                    in_head = False
            consumed = reader.read_count - tokenizer.stream.chunkSize + tokenizer.stream.chunkOffset
            if not in_head and consumed >= 1024:
                return None
    return None


def _meta_encoding(attributes: dict[str, str]) -> str | None:
    label = attributes.get("charset")
    if label is None and attributes.get("http-equiv", "").lower() == "content-type":
        match = _CHARSET.search(attributes.get("content", ""))
        if match:
            label = next(value for value in match.groups() if value is not None)
    if label is None or (encoding := _web_encoding.canonical_label(label)) is None:
        return None
    if encoding.startswith("UTF-16"):
        return "UTF-8"
    return "windows-1252" if encoding == "x-user-defined" else encoding
