from __future__ import annotations

from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.gitops import approved_package_runtime_status
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError


def assert_approved_package_runtime(package: SiteAiPackage) -> dict[str, object]:
    status = approved_package_runtime_status(
        package_path=package.package_path,
        approved_tag=package.approved_git_tag,
    )
    if status.get("managed") is False:
        raise SiteAiAssertionError(
            "approved site AI package is not in a Git worktree",
            failure_kind="approved_git_tag_mismatch",
            evidence=status,
        )
    if status.get("runtime_approved") is not True:
        raise SiteAiAssertionError(
            "approved site AI package runtime tree does not match approved Git tag",
            failure_kind="approved_git_tag_mismatch",
            evidence=status,
        )
    return status
