from __future__ import annotations

from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.tools import evidence_candidates

from aichiver.site_ai.authoring.tools.evidence import (
    _decode_html_artifact,
    _is_html_content_type,
)

from aichiver.site_ai.authoring.tools.queries_sql import _artifact_belongs_to_context

from aichiver.site_ai.authoring.tools.evidence_candidates import write_capture_candidates


def test_html_helpers_are_narrow_and_missing_artifacts_are_ignored() -> None:
    assert _is_html_content_type(" Text/HTML ; charset=UTF-8 ")
    assert _is_html_content_type("application/xhtml+xml")
    assert not _is_html_content_type("application/json")

    def missing(_path: str) -> bytes:
        raise FileNotFoundError

    storage = SimpleNamespace(get_bytes=missing)
    assert (
        _decode_html_artifact(
            storage,
            storage_path="missing",
            content_type="text/html",
        )
        is None
    )


def test_capture_candidates_accept_the_canonical_zero_capture_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        evidence_candidates,
        "_write_capture_samples",
        lambda _context, *, limit: [
            {
                "capture_id": 0,
                "url": "https://example.test/",
                "html": "<main>empty-id capture</main>",
            }
        ][:limit],
    )

    assert write_capture_candidates(None, limit=1) == [
        {"capture_id": 0, "url": "https://example.test/"}
    ]


@pytest.mark.parametrize("apex_domain_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_artifact_authorization_accepts_every_signed_int32_apex_identity(
    apex_domain_id: int,
) -> None:
    class EmptyQuery:
        def join(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def filter(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def order_by(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def limit(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def all(self) -> list[object]:
            return []

        def one_or_none(self) -> None:
            return None

    class EmptyDatabase:
        def __init__(self) -> None:
            self.query_count = 0

        def query(self, *_args: object, **_kwargs: object) -> EmptyQuery:
            self.query_count += 1
            return EmptyQuery()

    database = EmptyDatabase()
    context = SimpleNamespace(db=database, apex_domain_id=apex_domain_id)

    assert not _artifact_belongs_to_context(context, 0)
    assert database.query_count == 3
