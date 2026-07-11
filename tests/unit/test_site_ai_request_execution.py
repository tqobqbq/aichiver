from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.db.models import (
    ApexDomain,
    Base,
    FullDomain,
    GetUrl,
    SchemeCode,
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


def _persisted_get_frontier(original_url: str = "https://example.com/form"):
    from webarchiver.storage.shared import path_with_query

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    scheme = SchemeCode(name="https")
    db.add_all([full_domain, scheme])
    db.flush()
    frontier_url = GetUrl(
        full_domain_id=full_domain.id,
        scheme_code=scheme.id,
        path=path_with_query(original_url),
        original_url=original_url,
        is_deleted=False,
    )
    db.add(frontier_url)
    db.commit()
    return engine, db, frontier_url.id


def test_frontier_identity_rejects_soft_deleted_url_before_execution() -> None:
    import pytest

    from webarchiver.script_runtime.loader import ScriptNotFoundError

    engine, db, url_id = _persisted_get_frontier()
    try:
        db.get(GetUrl, url_id).is_deleted = True
        db.commit()
        service = ScriptExecutionService(
            extract_apex_domain_fn=MagicMock(
                side_effect=AssertionError("deleted frontier must not execute")
            ),
        )

        with pytest.raises(ScriptNotFoundError, match="Frontier URL not found"):
            service.execute_url(db, "https://example.com/form", url_id=url_id)
    finally:
        db.close()
        engine.dispose()


def test_frontier_identity_rejects_conflicting_request_url() -> None:
    import pytest

    engine, db, url_id = _persisted_get_frontier()
    try:
        service = ScriptExecutionService(
            extract_apex_domain_fn=MagicMock(
                side_effect=AssertionError("conflicting URL must not execute")
            ),
        )

        with pytest.raises(ValueError, match="conflicts with persisted frontier URL"):
            service.execute_url(db, "https://example.com/other", url_id=url_id)
    finally:
        db.close()
        engine.dispose()


def test_frontier_identity_accepts_host_case_and_explicit_default_port() -> None:
    engine, db, url_id = _persisted_get_frontier()
    try:
        expected = object()
        site_ai = SimpleNamespace(
            execute_controlled_apex=lambda session, **kwargs: expected,
            try_execute_route_script=lambda *args, **kwargs: None,
        )
        service = ScriptExecutionService(extract_apex_domain_fn=lambda url: "example.com")
        service._site_ai_execution = lambda: site_ai

        result = service.execute_url(db, "https://EXAMPLE.com:443/form", url_id=url_id)

        assert result is expected
    finally:
        db.close()
        engine.dispose()
