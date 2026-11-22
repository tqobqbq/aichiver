from __future__ import annotations

import pytest

from aichiver.extract.document_text import looks_like_challenge


@pytest.mark.parametrize("document", [
    "<body>Checking your browser before accessing</body>",
    "<script src='/cdn-cgi/challenge-platform/challenge.js'></script><p>Waiting</p>",
])
def test_shared_challenge_filter_recognizes_challenge_pages(document: str) -> None:
    assert looks_like_challenge(document)
