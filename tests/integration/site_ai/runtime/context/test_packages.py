from __future__ import annotations

import pytest

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, SiteAiPackage

from aichiver.site_ai.runtime.context.packages import DirectPackages

from aichiver.site_ai.runtime.package_registry import (
    PackageRegistry,
    PackageSnapshotError,
)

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
    registry = PackageRegistry(
        lambda _package_id: pytest.fail("unavailable target must not be pinned")
    )
    packages = DirectPackages(
        db,
        registry=registry,
        route_context_factory=lambda identity: identity,
    )

    with pytest.raises(PackageSnapshotError, match="current package is unavailable"):
        packages.route_for_url("https://updating.example/page")
