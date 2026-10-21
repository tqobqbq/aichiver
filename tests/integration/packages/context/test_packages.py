from __future__ import annotations

import pytest

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, SiteAiPackage

from aichiver.packages.context.packages import DirectPackages

from aichiver.packages.context.parent import PackageAdmission

pytestmark = pytest.mark.integration


def test_direct_package_lookup_allows_admission_while_target_is_waiting(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0),
            SiteAiPackage(
                id=7,
                current_commit_oid="c" * 40,
            ),
        )
    )
    db.flush()
    db.add(
        ApexDomain(
            apex_hostname="updating.example",
            site_ai_package_id=7,
        )
    )
    db.flush()
    from tests.helpers.routing import binding
    from sqlalchemy import select
    binding(db, db.scalar(select(ApexDomain.id)))
    def unreachable(*_args):
        pytest.fail("unavailable target must not be called")

    calls = []
    def admit_foreign(package_id, urls):
        calls.append((package_id, urls))
        return [True] * len(urls)
    admission = PackageAdmission(0, admit_local=unreachable, admit_foreign=admit_foreign)
    packages = DirectPackages(db, admission=admission)

    assert packages.can_admit_url("https://updating.example/page")
    assert calls == [(7, ["https://updating.example/page"])]
