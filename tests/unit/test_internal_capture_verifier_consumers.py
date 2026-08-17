from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest

from webarchiver.application import topic_term_mining as term_mining
from webarchiver.capture_identity import capture_finished_at, pack_capture_id
from webarchiver.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from webarchiver.site_ai import tool_evidence
from webarchiver.site_ai import tool_queries_apex
from webarchiver.site_ai import tool_queries_sql


def _selection(
    project_second: int,
    *,
    url_id: int = 3,
    full_domain_id: int = 4,
    artifact_id: int = 7,
    kind: str = "get",
    content_type: str = "text/html; charset=utf-8",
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
        kind=kind,
        capture=capture,
        url=SimpleNamespace(id=url_id, full_domain_id=full_domain_id),
        artifact=artifact,
        original_url="https://example.test/page",
        capture_second=int(capture_finished_at(capture_id).timestamp()),
        response_content_type=content_type,
    )


def test_topic_mining_batches_graph_verification_and_checks_url_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        SimpleNamespace(url_id=index, last_capture_id=pack_capture_id(index, 0, 1))
        for index in range(1, 6)
    ]
    calls: list[list[int]] = []

    def selections(_db: object, *, capture_kind: str, capture_ids: list[int]):
        assert capture_kind == "get"
        calls.append(list(capture_ids))
        return [
            _selection(
                index,
                url_id=index,
                artifact_id=index,
            )
            for index in range(1, 6)
            if pack_capture_id(index, 0, 1) in capture_ids
        ]

    monkeypatch.setattr(term_mining.capture_lookup, "MAX_CAPTURE_SELECTION_BATCH_SIZE", 2)
    monkeypatch.setattr(term_mining.capture_lookup, "capture_selections", selections)

    verified = term_mining._verified_capture_map(  # noqa: SLF001
        object(),  # type: ignore[arg-type]
        rows,
    )

    assert [len(call) for call in calls] == [2, 2, 1]
    assert set(verified) == {row.last_capture_id for row in rows}

    wrong_url = _selection(6, url_id=9)
    with pytest.raises(ReplayGraphError, match="does not belong"):
        term_mining._verified_capture_text(  # noqa: SLF001
            object(),  # type: ignore[arg-type]
            url_id=10,
            selection=wrong_url,
            loader=lambda *_args: "must not run",
        )


def test_topic_mining_default_loader_uses_verified_payload_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    payload = (
        b'{"profile":"webarchiver.site-ai-useful-artifact-v1",'
        b'"useful_text":"verified text"}'
    )
    monkeypatch.setattr(
        term_mining.capture_lookup,
        "read_selection_bytes",
        lambda selected: payload if selected is selection else b"",
    )

    assert term_mining._verified_capture_text(  # noqa: SLF001
        object(),  # type: ignore[arg-type]
        url_id=3,
        selection=selection,
        loader=term_mining._load_capture_text,  # noqa: SLF001
    ) == "verified text"

    def corrupt(_selection: object) -> bytes:
        raise ReplayStorageError("payload corrupt")

    monkeypatch.setattr(term_mining.capture_lookup, "read_selection_bytes", corrupt)
    with pytest.raises(ReplayStorageError, match="payload corrupt"):
        term_mining._verified_capture_text(  # noqa: SLF001
            object(),  # type: ignore[arg-type]
            url_id=3,
            selection=selection,
            loader=term_mining._load_capture_text,  # noqa: SLF001
        )


def test_site_ai_html_samples_use_batch_graph_and_payload_verifiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    calls: list[tuple[str, list[int]]] = []

    def selections(_db: object, *, capture_kind: str, capture_ids: list[int]):
        calls.append((capture_kind, list(capture_ids)))
        return [selection]

    monkeypatch.setattr(tool_evidence.capture_lookup, "capture_selections", selections)
    monkeypatch.setattr(
        tool_evidence,
        "_apex_full_domain_ids",
        lambda *_args, **_kwargs: {4},
    )
    monkeypatch.setattr(
        tool_evidence.capture_lookup,
        "read_selection_bytes",
        lambda selected: b"<html>verified</html>" if selected is selection else b"",
    )
    context = SimpleNamespace(
        db=object(),
        storage=object(),
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    samples = tool_evidence._apex_html_samples(  # noqa: SLF001
        context,
        1,
        capture_ids=[int(selection.capture.id)],
    )

    assert calls == [("get", [int(selection.capture.id)])]
    assert samples == [
        {
            "capture_id": int(selection.capture.id),
            "url": selection.original_url,
            "html": "<html>verified</html>",
        }
    ]

    def corrupt(_selection: object) -> bytes:
        raise ReplayStorageError("payload corrupt")

    monkeypatch.setattr(tool_evidence.capture_lookup, "read_selection_bytes", corrupt)
    with pytest.raises(ReplayStorageError, match="payload corrupt"):
        tool_evidence._apex_html_samples(  # noqa: SLF001
            context,
            1,
            capture_ids=[int(selection.capture.id)],
        )


def test_site_ai_apex_queries_publish_only_verified_selections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    monkeypatch.setattr(
        tool_queries_apex,
        "_apex_capture_page",
        lambda *_args, **_kwargs: [selection],
    )
    context = SimpleNamespace(apex_domain_id=1)

    captures = tool_queries_apex._query_captures(context, {})  # noqa: SLF001
    artifacts = tool_queries_apex._query_artifacts(context, {})  # noqa: SLF001

    assert captures["items"][0]["capture_id"] == selection.capture.id  # type: ignore[index]
    assert artifacts["items"][0]["artifact_id"] == selection.artifact.id  # type: ignore[index]


def test_site_ai_capture_summary_fails_closed_on_payload_corruption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    monkeypatch.setattr(
        tool_queries_apex.capture_lookup,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )
    monkeypatch.setattr(
        tool_queries_apex,
        "_selection_belongs_to_apex",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        tool_queries_apex.capture_lookup,
        "read_selection_bytes",
        lambda selected: b"<html>verified</html>" if selected is selection else b"",
    )
    context = SimpleNamespace(db=object(), storage=object(), apex_domain_id=1)

    summary = tool_queries_apex._fetch_capture_summary(  # noqa: SLF001
        context,
        {"capture_id": int(selection.capture.id)},
    )

    assert summary["status"] == "ok"
    assert summary["artifact_summary"]["available"] is True  # type: ignore[index]

    def corrupt(_selection: object) -> bytes:
        raise ReplayStorageError("payload corrupt")

    monkeypatch.setattr(
        tool_queries_apex.capture_lookup,
        "read_selection_bytes",
        corrupt,
    )
    with pytest.raises(ReplayStorageError, match="payload corrupt"):
        tool_queries_apex._fetch_capture_summary(  # noqa: SLF001
            context,
            {"capture_id": int(selection.capture.id)},
        )


def test_site_ai_artifact_content_uses_verified_response_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection = _selection(2)
    monkeypatch.setattr(
        tool_queries_sql,
        "_verified_artifact_selection",
        lambda _context, artifact_id: (
            selection if artifact_id == selection.artifact.id else None
        ),
    )
    monkeypatch.setattr(
        tool_queries_sql.capture_lookup,
        "read_selection_bytes",
        lambda selected: b"verified payload" if selected is selection else b"",
    )
    context = SimpleNamespace(
        db=object(),
        storage=object(),
        apex_domain_id=1,
        artifact_read_ranges={},
    )

    result = tool_queries_sql._fetch_artifact_content(  # noqa: SLF001
        context,
        {"artifact_id": selection.artifact.id},
    )

    assert result["status"] == "ok"
    assert result["text"] == "verified payload"
    assert tool_queries_sql._artifact_belongs_to_context(  # noqa: SLF001
        context,
        selection.artifact.id,
    )

    def corrupt(_selection: object) -> bytes:
        raise ReplayStorageError("digest mismatch")

    monkeypatch.setattr(tool_queries_sql.capture_lookup, "read_selection_bytes", corrupt)
    with pytest.raises(ReplayStorageError, match="digest mismatch"):
        tool_queries_sql._fetch_artifact_content(  # noqa: SLF001
            context,
            {"artifact_id": selection.artifact.id},
        )
