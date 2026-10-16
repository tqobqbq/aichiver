"""Transient document decoding and readable text for content evidence."""

from __future__ import annotations

import codecs
from email.message import Message
from html.parser import HTMLParser
import re

from charset_normalizer import from_bytes


_TEXT_MEDIA_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
_CHALLENGE_HTML_MARKERS = (
    "/cdn-cgi/challenge-platform/",
    "cf-chl-",
    "g-recaptcha",
    "h-captcha",
    "turnstile-wrapper",
    "attention required! | cloudflare",
)
_CHALLENGE_TEXT_MARKERS = (
    "verify you are human",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "performing security verification",
)
_BOM_ENCODINGS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
    (codecs.BOM_UTF8, "utf-8-sig"),
)
_WHITESPACE = re.compile(r"\s+")


def decode_artifact_document(raw: bytes) -> str:
    """Decode persisted document bytes for existing page evidence consumers."""

    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        match = from_bytes(raw).best()
        return (
            str(match) if match is not None else raw.decode("utf-8", errors="replace")
        )


def mining_readable_text(
    body: bytes,
    content_type: str,
    status_code: int,
) -> str | None:
    """Extract current response text, preserving hard phrase boundaries.

    HTTP errors, binary media, challenge pages and empty extractions contribute
    no evidence. HTML source whitespace follows inline rendering; block tags,
    ``br`` and preformatted newlines remain hard boundaries. Plain text keeps
    its line boundaries. No page identity or extracted text is persisted here.
    """

    if not body or not 200 <= status_code < 300 or status_code in {204, 205}:
        return None
    media_type = content_type.partition(";")[0].strip().casefold()
    if media_type not in _TEXT_MEDIA_TYPES:
        return None
    document = _decode_response_text(body, content_type)
    if document is None or looks_like_challenge(document):
        return None
    if media_type == "text/plain":
        text = _normalize_lines(document)
    else:
        parser = _MiningHtmlTextParser()
        try:
            parser.feed(document)
            parser.close()
        except (ValueError, AssertionError):
            return None
        text = parser.text()
    return text or None


def looks_like_challenge(document: str) -> bool:
    """Shared bounded challenge-page check for page value and term mining."""

    bounded = document[:65_536].casefold()
    if any(marker in bounded for marker in _CHALLENGE_HTML_MARKERS):
        return True
    if len(bounded) > 16_384:
        return False
    return any(marker in bounded for marker in _CHALLENGE_TEXT_MARKERS)


def _decode_response_text(body: bytes, content_type: str) -> str | None:
    message = Message()
    message["content-type"] = content_type
    encoding = next(
        (encoding for bom, encoding in _BOM_ENCODINGS if body.startswith(bom)),
        message.get_content_charset(),
    )
    document = None
    if encoding:
        try:
            document = body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            pass
    if document is None:
        if any(byte < 32 and byte not in b"\t\n\r\f" for byte in body):
            return None
        document = decode_artifact_document(body)
    if any(
        (ord(char) < 32 and char not in "\t\n\r\f")
        or 127 <= ord(char) < 160
        or char == "\ufffd"
        for char in document
    ):
        return None
    return document


def _normalize_lines(value: str) -> str:
    return "\n".join(
        line for raw in value.splitlines() if (line := " ".join(raw.split()))
    )


class _MiningHtmlTextParser(HTMLParser):
    _SKIP_TAGS = {
        "head", "script", "style", "noscript", "template",
        "nav", "aside", "form", "iframe", "svg", "canvas",
    }
    _BLOCK_TAGS = {
        "address", "article", "aside", "blockquote", "body", "br", "caption",
        "dd", "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
        "header", "hr", "li", "main", "menu", "nav", "ol", "p", "pre",
        "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead",
        "tr", "ul",
    }
    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_stack: list[str] = []
        self._pre_depth = 0
        self._content_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.rsplit(":", 1)[-1]
        if self._skip_stack:
            if tag not in self._VOID_TAGS:
                self._skip_stack.append(tag)
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        if tag in self._SKIP_TAGS or (
            tag in {"header", "footer"} and not self._content_depth
        ):
            self._skip_stack.append(tag)
        elif tag == "pre":
            self._pre_depth += 1
        elif tag in {"main", "article"}:
            self._content_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.rsplit(":", 1)[-1]
        if self._skip_stack:
            if tag in self._skip_stack:
                index = len(self._skip_stack) - 1 - self._skip_stack[::-1].index(tag)
                del self._skip_stack[index:]
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        if tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)
        elif tag in {"main", "article"}:
            self._content_depth = max(0, self._content_depth - 1)

    def handle_data(self, data: str) -> None:
        if not self._skip_stack:
            self._parts.append(data if self._pre_depth else _WHITESPACE.sub(" ", data))

    def text(self) -> str:
        return _normalize_lines("".join(self._parts))


__all__ = ["decode_artifact_document", "looks_like_challenge", "mining_readable_text"]
