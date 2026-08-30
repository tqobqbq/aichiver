from __future__ import annotations

from types import SimpleNamespace

import pytest

from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import CaptureRef

from aichiver.db.enums import ApexDomainStatus

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    SweepState,
)

from aichiver.site_ai.extensions.frontier import FrontierSelection

from aichiver.site_ai.runtime.settlement.driver import PostgresSettlementDriver
from aichiver.site_ai.runtime.settlement.errors import OperationSelectionConflict

from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
)

from aichiver.site_ai.runtime.protocol.operations import (
    ProcessUrlOperation,
    RenderOperation,
)

from aichiver.time import decode_project_second
from aichiver.url_identity import path_digest



class _Packages:
    def route_for_url(self, **_kwargs: object) -> object:
        raise AssertionError("URL admission is not used by settlement tests")


def _production_driver(
    session: Session,
) -> tuple[PostgresSettlementDriver, DirectUrls, ProcessUrlOperation, str]:
    session.add_all(
        (
            SiteAiPackage(id=0, is_active=True),
            SweepState(
                id=1,
                cursor=0,
                sweep_started_at=decode_project_second(1),
                fixed_tail=33,
                threshold_round=1_000_000,
                urgency_policy_version="render-test-v1",
            ),
        )
    )
    session.flush()
    apex = ApexDomain(
        id=31,
        apex_hostname="settlement.example",
        site_ai_package_id=0,
        status=ApexDomainStatus.ACTIVE,
        site_ai_package_waiting=False,
    )
    session.add(apex)
    session.flush()
    domain = FullDomain(id=32, apex_domain_id=31, subdomain=None)
    session.add(domain)
    session.flush()
    url = GetUrl(
        id=33,
        full_domain_id=32,
        is_https=True,
        path_digest=path_digest("/page"),
        path="/page",
    )
    session.add(url)
    session.flush()
    session.add(GetUrlState(url_id=33))
    session.commit()
    urls = DirectUrls(
        session,
        packages=_Packages(),
        target_context_factory=lambda _identity: object(),
        learning=UNAVAILABLE_LEARNING,
        feedback_leases=UNAVAILABLE_FAST_FEEDBACK_LEASES,
        current_url_id=33,
    )
    factory = sessionmaker(bind=session.get_bind(), expire_on_commit=False)
    driver = PostgresSettlementDriver(
        session,
        urls=urls,
        session_factory=factory,
    )
    operation = ProcessUrlOperation(FrontierSelection(33, 1, None, None))
    return driver, urls, operation, "https://settlement.example/page"


def test_production_render_rechecks_capture_url_and_current_route(
    postgres_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, _urls, _operation, url = _production_driver(postgres_session)
    url_row = postgres_session.get(GetUrl, 33)
    assert url_row is not None
    calls: list[tuple[str, int]] = []

    def select_capture(
        _db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> object:
        calls.append((capture_kind, capture_id))
        return SimpleNamespace(original_url=url, url=url_row)

    monkeypatch.setattr(
        "aichiver.site_ai.runtime.settlement.frontend.capture_lookup.capture_selection",
        select_capture,
    )
    binding = driver.load_render(RenderOperation(url, CaptureRef("get", 91)))

    assert calls == [("get", 91)]
    assert binding.package_id == 0
    assert binding.apex_domain_id == 31
    assert binding.apex_hostname == "settlement.example"

    with pytest.raises(OperationSelectionConflict, match="does not belong"):
        driver.load_render(
            RenderOperation("https://settlement.example/other", CaptureRef("get", 91))
        )
