from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest

from aichiver.application.learning import term_mining
from aichiver.capture_identity import capture_finished_at, pack_capture_id
from aichiver.replay.capture_lookup import ReplayGraphError, ReplayStorageError


def _selection(
    project_second: int,
    *,
    url_id: int = 3,
    artifact_id: int = 7,
) -> SimpleNamespace:
    capture_id = pack_capture_id(project_second, 0, 1)
    artifact = SimpleNamespace(
        id=artifact_id,
        file_id=1,
        offset=0,
        content_key=UUID(int=artifact_id),
        content_hash=b"x" * 11,
        size_bytes=12,
        storage_path=f"pack/{artifact_id}",
    )
    capture = SimpleNamespace(
        id=capture_id,
        url_id=url_id,
        artifact_id=artifact_id,
        response_artifact_id=artifact_id,
        content_type_code=1,
        http_status=200,
        final_url_override=None,
    )
    return SimpleNamespace(
        kind="get",
        capture=capture,
        url=SimpleNamespace(id=url_id, full_domain_id=4),
        artifact=artifact,
        original_url="https://example.test/page",
        capture_second=int(capture_finished_at(capture_id).timestamp()),
        response_content_type="text/html; charset=utf-8",
    )


def test_topic_mining_batches_graph_verification_and_checks_url_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        SimpleNamespace(
            url_id=index,
            capture_id=pack_capture_id(index, 0, 1),
        )
        for index in range(1, 6)
    ]
    calls: list[list[int]] = []

    def selections(_db: object, *, capture_kind: str, capture_ids: list[int]):
        assert capture_kind == "get"
        calls.append(list(capture_ids))
        return [
            _selection(index, url_id=index, artifact_id=index)
            for index in range(1, 6)
            if pack_capture_id(index, 0, 1) in capture_ids
        ]

    monkeypatch.setattr(term_mining.capture_lookup, "MAX_CAPTURE_SELECTION_BATCH_SIZE", 2)
    monkeypatch.setattr(term_mining.capture_lookup, "capture_selections", selections)

    verified = term_mining._verified_capture_map(object(), rows)  # noqa: SLF001

    assert [len(call) for call in calls] == [2, 2, 1]
    assert set(verified) == {row.capture_id for row in rows}
    with pytest.raises(ReplayGraphError, match="does not belong"):
        term_mining._verified_capture_text(  # noqa: SLF001
            object(),
            url_id=10,
            selection=_selection(6, url_id=9),
            loader=lambda *_args: "must not run",
        )


def test_topic_mining_default_loader_uses_verified_payload_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    payload = (
        b'{"profile":"aichiver.site-ai-useful-artifact-v1",'
        b'"useful_text":"verified text"}'
    )
    monkeypatch.setattr(
        term_mining.capture_lookup,
        "read_selection_bytes",
        lambda selected: payload if selected is selection else b"",
    )

    assert term_mining._verified_capture_text(  # noqa: SLF001
        object(),
        url_id=3,
        selection=selection,
        loader=term_mining._load_capture_text,  # noqa: SLF001
    ) == "verified text"

    def corrupt(_selection: object) -> bytes:
        raise ReplayStorageError("payload corrupt")

    monkeypatch.setattr(term_mining.capture_lookup, "read_selection_bytes", corrupt)
    with pytest.raises(ReplayStorageError, match="payload corrupt"):
        term_mining._verified_capture_text(  # noqa: SLF001
            object(),
            url_id=3,
            selection=selection,
            loader=term_mining._load_capture_text,  # noqa: SLF001
        )
