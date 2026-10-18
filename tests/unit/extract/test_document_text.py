from __future__ import annotations

import codecs

import pytest

from aichiver.extract.document_text import decode_artifact_document, looks_like_challenge


def test_existing_artifact_decoder_retains_utf8_bom_behavior() -> None:
    assert decode_artifact_document(codecs.BOM_UTF8 + "福沢祐巳".encode()) == "福沢祐巳"


@pytest.mark.parametrize("document", [
    "<body>Checking your browser before accessing</body>",
    "<script src='/cdn-cgi/challenge-platform/challenge.js'></script><p>Waiting</p>",
])
def test_shared_challenge_filter_recognizes_challenge_pages(document: str) -> None:
    assert looks_like_challenge(document)
