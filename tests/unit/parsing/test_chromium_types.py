"""Upstream MIME examples plus the crawler's distinct three-way mapping."""
import ast
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import pytest

from aichiver import _chromium_types as native
from aichiver.db.enums import UrlKind
from aichiver.parsing.html import parse_html
from aichiver.parsing.links import extract_document_references
from aichiver.url_kinds import classify_response, is_page_response

ROOT = Path(__file__).resolve().parents[3]
UPSTREAM = ROOT / "third_party/chromium/upstream"


def _cpp_bytes(value):
    return b"".join(ast.literal_eval("b" + literal) for literal in re.findall(r'"(?:[^"\\]|\\.)*"', value))


def _upstream_sniff_cases():
    source = (UPSTREAM / "net/base/mime_sniffer_unittest.cc").read_text()
    literal = r'"(?:[^"\\]|\\.)*"'
    strings = rf'{literal}(?:\s*{literal})*'
    pattern = re.compile(
        rf'EXPECT_EQ\(\s*({literal})\s*,\s*SniffMimeType\(\s*'
        rf'(?:MakeConstantString\(\s*({strings})\s*\)|({strings}))\s*,\s*'
        rf'({strings})\s*,\s*({strings})\s*\)\s*\)', re.S,
    )
    cases = []
    for match in pattern.finditer(source):
        expected, wrapped, direct, url, hint = match.groups()
        url = _cpp_bytes(url).decode()
        if url and urlsplit(url).scheme not in {"http", "https"}:
            continue  # Browser/file URL adapters are outside the crawler's boundary.
        cases.append(pytest.param(
            _cpp_bytes(wrapped or direct), url, _cpp_bytes(hint).decode(), _cpp_bytes(expected).decode(),
            id=f"upstream-line-{source.count(chr(10), 0, match.start()) + 1}",
        ))
    assert len(cases) >= 40
    return cases


@pytest.mark.parametrize("body,url,hint,expected", _upstream_sniff_cases())
def test_original_chromium_sniff_examples(body, url, hint, expected):
    parts = urlsplit(url)
    actual, _enough = native.sniff(parts.scheme, parts.path, hint, "", body)
    assert actual == expected


def test_native_revision_matches_frozen_source():
    manifest = json.loads((ROOT / "third_party/chromium/manifest.json").read_text())
    assert native.REVISION == manifest["revision"]


@pytest.mark.parametrize("header,expected", [
    ("", False), ('inline; filename="a,b.pdf"', False), ('filename="attachment.txt"', False),
    (' AtTaChMeNt ; filename="page.html"', True), ("unknown-token; filename=a", True),
    ("invalid token; filename=a", False), ('"attachment"; filename=a', False),
    ('attachment, inline', True), ('inline, attachment', False),
    ('inline; filename="a,b.pdf", attachment', False),
])
def test_disposition_is_a_type_decision_not_a_filename_guess(header, expected):
    assert native.is_attachment(header) is expected


def test_browser_display_capability_does_not_define_crawler_page_kind():
    assert classify_response("https://e.test/x", "application/pdf").kind == UrlKind.ATTACHMENT
    assert classify_response("https://e.test/x", "image/svg+xml").kind == UrlKind.RESOURCE
    assert classify_response("https://e.test/x", "text/html", "attachment").kind == UrlKind.ATTACHMENT
    assert classify_response("https://e.test/a.exe", "text/html").kind == UrlKind.PAGE


def test_nosniff_and_opaque_binary_are_not_promoted_to_html():
    html = b"<!doctype html><html><title>test</title>"
    assert classify_response("https://e.test/x", "", prefix=html, eof=True).kind == UrlKind.PAGE
    assert classify_response("https://e.test/x", "", nosniff="nosniff", prefix=html).kind == UrlKind.ATTACHMENT
    assert classify_response("https://e.test/x", "", nosniff="nosniff, other", prefix=html).kind == UrlKind.ATTACHMENT
    assert classify_response("https://e.test/x", "application/octet-stream", prefix=html).kind == UrlKind.ATTACHMENT


@pytest.mark.parametrize("kind, content_type, expected", [
    ("page", "application/json", True),
    (None, "text/html; charset=UTF-8", True),
    (None, "application/xhtml+xml", True),
    (None, "application/json", False),
    (None, None, False),
    ("resource", "text/html", False),
])
def test_page_response_prefers_persisted_kind_over_mime(kind, content_type, expected):
    assert is_page_response(kind, content_type) is expected


def test_connection_hints_never_become_content_candidates():
    refs = extract_document_references("https://e.test/", parse_html('''
        <link rel="dns-prefetch" href="//ajax.googleapis.com">
        <link rel="preconnect" href="https://cdn.example.test">
        <link rel="stylesheet" href="/style">
        <a download href="/image.png">Download</a>
        <a href="/page">Page</a>
    '''))
    assert [link.target_url for link in refs.html_links] == ["https://e.test/page"]
    assert [(a.kind, a.presentation_dependency) for a in refs.assets] == [("stylesheet", True), ("attachment", False)]
