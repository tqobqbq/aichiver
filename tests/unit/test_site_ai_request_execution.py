from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    Base,
    ContentTypeCode,
    FullDomain,
    RequestBody,
    RequestMethodCode,
    SchemeCode,
    Url,
)
from webarchiver.site_ai.execution import SiteAiExecutionService
from webarchiver.site_ai.records import STAGING_STAGE


def test_staging_execution_forwards_request_identity(monkeypatch) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    db.add(apex)
    db.flush()
    staging = SimpleNamespace(id=7)
    monkeypatch.setattr(
        "webarchiver.site_ai.execution.staging_package_for_apex",
        lambda session, apex_id: staging,
    )
    expected = object()
    calls: list[dict[str, object]] = []
    service = SiteAiExecutionService(
        load_script_module_fn=lambda path: None,
        execute_with_script=lambda *args, **kwargs: None,
    )

    def execute_package(session, *, url, package, stage, **capture_kwargs):
        calls.append(
            {
                "session": session,
                "url": url,
                "package": package,
                "stage": stage,
                **capture_kwargs,
            }
        )
        return expected

    service.execute_package = execute_package

    result = service.execute_controlled_apex(
        db,
        apex=apex,
        url="https://example.com/form",
        request_method="post",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
    )

    assert result is expected
    assert calls == [
        {
            "session": db,
            "url": "https://example.com/form",
            "package": staging,
            "stage": STAGING_STAGE,
            "request_method": "post",
            "request_body": b"a=1",
            "request_content_type": "application/x-www-form-urlencoded",
        }
    ]
    db.close()
    engine.dispose()


def test_script_execution_forwards_request_identity_to_controlled_apex() -> None:
    db = MagicMock()
    apex = SimpleNamespace(id=3, apex_hostname="example.com", route_script_id=0)
    db.query.return_value.filter.return_value.one_or_none.return_value = apex
    expected = object()
    controlled_calls: list[dict[str, object]] = []
    site_ai = SimpleNamespace(
        execute_controlled_apex=lambda session, **kwargs: (
            controlled_calls.append({"session": session, **kwargs}) or expected
        ),
        try_execute_route_script=lambda *args, **kwargs: None,
    )
    service = ScriptExecutionService(extract_apex_domain_fn=lambda url: "example.com")
    service._site_ai_execution = lambda: site_ai

    result = service.execute_url(
        db,
        "https://example.com/form",
        request_method="post",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
    )

    assert result is expected
    assert controlled_calls == [
        {
            "session": db,
            "apex": apex,
            "url": "https://example.com/form",
            "request_method": "post",
            "request_body": b"a=1",
            "request_content_type": "application/x-www-form-urlencoded",
        }
    ]


def test_frontier_execution_restores_persisted_post_request_identity() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    scheme = SchemeCode(name="https")
    method = RequestMethodCode(name="post")
    content_type = ContentTypeCode(name="application/json")
    artifact_file = ArtifactFile(id=1, written_bytes=8)
    db.add_all([full_domain, scheme, method, content_type, artifact_file])
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=8,
        content_hash="0123456789abcdef0123456789abcdef",
        is_deleted=False,
    )
    db.add(artifact)
    db.flush()
    request_body = RequestBody(
        artifact_id=artifact.id,
        request_content_type_code=content_type.id,
    )
    db.add(request_body)
    db.flush()
    frontier_url = Url(
        full_domain_id=full_domain.id,
        scheme_code=scheme.id,
        method_code=method.id,
        request_body_id=request_body.id,
        path="/form",
        original_url="https://example.com/form",
    )
    db.add(frontier_url)
    db.commit()

    expected = object()
    controlled_calls: list[dict[str, object]] = []
    site_ai = SimpleNamespace(
        execute_controlled_apex=lambda session, **kwargs: (
            controlled_calls.append({"session": session, **kwargs}) or expected
        ),
        try_execute_route_script=lambda *args, **kwargs: None,
    )

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            assert key == artifact.storage_path
            return b'{"x": 1}'

    service = ScriptExecutionService(
        extract_apex_domain_fn=lambda url: "example.com",
        artifact_storage_factory=Storage,
    )
    service._site_ai_execution = lambda: site_ai

    result = service.execute_url(
        db,
        "https://example.com/form",
        url_id=frontier_url.id,
    )

    assert result is expected
    assert controlled_calls == [
        {
            "session": db,
            "apex": apex,
            "url": "https://example.com/form",
            "request_method": "post",
            "request_body": b'{"x": 1}',
            "request_content_type": "application/json",
        }
    ]
    db.close()
    engine.dispose()


def _persisted_post_frontier(
    original_url: str = "https://example.com/form",
):
    from webarchiver.storage.shared import path_with_query

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    scheme = SchemeCode(name="https")
    method = RequestMethodCode(name="post")
    content_type = ContentTypeCode(name="application/json")
    artifact_file = ArtifactFile(id=1, written_bytes=2)
    db.add_all([full_domain, scheme, method, content_type, artifact_file])
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=2,
        content_hash="abcdef0123456789abcdef0123456789",
        is_deleted=False,
    )
    db.add(artifact)
    db.flush()
    request_body = RequestBody(
        artifact_id=artifact.id,
        request_content_type_code=content_type.id,
    )
    db.add(request_body)
    db.flush()
    frontier_url = Url(
        full_domain_id=full_domain.id,
        scheme_code=scheme.id,
        method_code=method.id,
        request_body_id=request_body.id,
        path=path_with_query(original_url),
        original_url=original_url,
        is_deleted=False,
    )
    db.add(frontier_url)
    db.commit()
    return engine, db, frontier_url.id, artifact.id


def test_frontier_restore_rejects_soft_deleted_url_before_storage_or_network() -> None:
    import pytest

    from webarchiver.script_runtime.loader import ScriptNotFoundError

    engine, db, url_id, _artifact_id = _persisted_post_frontier()
    storage_factory = MagicMock(
        side_effect=AssertionError("deleted frontier must not read artifact storage")
    )
    try:
        db.get(Url, url_id).is_deleted = True
        db.commit()
        service = ScriptExecutionService(
            extract_apex_domain_fn=MagicMock(
                side_effect=AssertionError("deleted frontier must not execute")
            ),
            artifact_storage_factory=storage_factory,
        )

        with pytest.raises(ScriptNotFoundError, match="Frontier URL not found"):
            service.execute_url(
                db,
                "https://example.com/form",
                url_id=url_id,
            )

        storage_factory.assert_not_called()
    finally:
        db.close()
        engine.dispose()


def test_frontier_restore_rejects_soft_deleted_artifact_before_storage_or_network() -> None:
    import pytest

    from webarchiver.script_runtime.loader import ScriptNotFoundError

    engine, db, url_id, artifact_id = _persisted_post_frontier()
    storage_factory = MagicMock(
        side_effect=AssertionError("deleted artifact must not read storage")
    )
    try:
        db.get(Artifact, artifact_id).is_deleted = True
        db.commit()
        service = ScriptExecutionService(
            extract_apex_domain_fn=MagicMock(
                side_effect=AssertionError("deleted artifact must not execute")
            ),
            artifact_storage_factory=storage_factory,
        )

        with pytest.raises(
            ScriptNotFoundError,
            match="Request body dependencies missing",
        ):
            service.execute_url(
                db,
                "https://example.com/form",
                url_id=url_id,
            )

        storage_factory.assert_not_called()
    finally:
        db.close()
        engine.dispose()


def test_frontier_restore_uses_exact_persisted_target_identity_before_storage() -> None:
    import pytest

    cases = (
        (
            "https://example.com/form?utm_source=archive",
            "https://example.com/form",
            "conflicts with persisted frontier URL",
        ),
        (
            "https://example.com/form?a=1&b=2",
            "https://example.com/form?b=2&a=1",
            "conflicts with persisted frontier URL",
        ),
        (
            "https://example.com/form/",
            "https://example.com/form",
            "conflicts with persisted frontier URL",
        ),
        (
            "https://example.com/form",
            "https://user:secret@example.com/form",
            "URL userinfo is not supported",
        ),
    )
    for persisted_url, requested_url, reason in cases:
        engine, db, url_id, _artifact_id = _persisted_post_frontier(
            persisted_url
        )
        storage_factory = MagicMock(
            side_effect=AssertionError(
                "mismatched target must not read storage"
            )
        )
        try:
            service = ScriptExecutionService(
                extract_apex_domain_fn=MagicMock(
                    side_effect=AssertionError(
                        "mismatched target must not execute"
                    )
                ),
                artifact_storage_factory=storage_factory,
            )

            with pytest.raises(ValueError, match=reason):
                service.execute_url(
                    db,
                    requested_url,
                    url_id=url_id,
                )

            storage_factory.assert_not_called()
        finally:
            db.close()
            engine.dispose()


def test_frontier_restore_accepts_host_case_and_explicit_default_port() -> None:
    engine, db, url_id, _artifact_id = _persisted_post_frontier(
        "https://EXAMPLE.com:443/form?a=1&b=2"
    )

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            _ = key
            return b"{}"

    try:
        service = ScriptExecutionService(artifact_storage_factory=Storage)
        restored = service._restore_frontier_request_identity(
            db,
            url="https://example.COM/form?a=1&b=2",
            url_id=url_id,
            capture_kwargs={},
        )

        assert restored == {
            "request_method": "post",
            "request_body": b"{}",
            "request_content_type": "application/json",
        }
    finally:
        db.close()
        engine.dispose()
