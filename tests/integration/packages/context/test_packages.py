from __future__ import annotations

import pytest

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, SiteAiPackage

from aichiver.packages.context.packages import DirectPackages

from aichiver.packages.context.parent import PackageAdmission
from aichiver.packages.contracts import PackageUnavailable

pytestmark = pytest.mark.integration


def test_direct_package_lookup_blocks_an_updating_target_binding(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0, is_active=True),
            SiteAiPackage(
                id=7,
                is_active=True,
                current_commit_oid="c" * 40,
            ),
        )
    )
    db.flush()
    db.add(
        ApexDomain(
            apex_hostname="updating.example",
            site_ai_package_id=7,
            site_ai_package_waiting=True,
        )
    )
    db.flush()
    def unreachable(*_args):
        pytest.fail("unavailable target must not be called")

    admission = PackageAdmission(0, admit_local=unreachable, admit_foreign=unreachable)
    packages = DirectPackages(db, admission=admission)

    with pytest.raises(PackageUnavailable, match="package is unavailable"):
        packages.can_admit_url("https://updating.example/page")
