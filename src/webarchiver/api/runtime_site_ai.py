from __future__ import annotations

from webarchiver.api.review_dossier import bounded_limit, package_review_payload, package_summary
from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.autonomy import (
    apply_autonomy_resources,
    approve_autonomy as approve_autonomous_package,
    enforce_autonomy_storage_limit,
    run_autonomous_once,
)
from webarchiver.site_ai.package_governance import approve_candidate_package, reject_candidate_package
from webarchiver.site_ai.review_assets import write_global_asset, write_package_asset
from webarchiver.site_ai.review_governance import record_human_instruction, record_production_review_decision
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService


class SiteAiReviewService:
    def __init__(self, *, generation_service: SiteAiCrawlerGenerationService | None = None) -> None:
        self.generation_service = generation_service or SiteAiCrawlerGenerationService()

    def list_packages(self, db, *, status: str | None = None, limit: int = 50) -> dict[str, object]:
        query = db.query(SiteAiPackage)
        if status:
            query = query.filter(SiteAiPackage.status == status)
        rows = query.order_by(SiteAiPackage.id.desc()).limit(bounded_limit(limit)).all()
        return {"items": [package_summary(db, package) for package in rows]}

    def request_generation(
        self,
        db,
        *,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> dict[str, object]:
        return self.generation_service.request_generation_for_apex(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
        )

    def package_review(self, db, *, package_id: int, url: str | None = None) -> dict[str, object]:
        package = _package(db, package_id)
        return package_review_payload(db, package=package, url=url)

    def approve_package(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = approve_candidate_package(db, package_id=package_id, review_note=review_note)
        db.commit()
        return self.package_review(db, package_id=package.id)

    def reject_package(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = reject_candidate_package(db, package_id=package_id, review_note=review_note)
        db.commit()
        return self.package_review(db, package_id=package.id)

    def record_instruction(
        self,
        db,
        *,
        package_id: int,
        instruction: str,
        reviewer: str | None = None,
    ) -> dict[str, object]:
        package = record_human_instruction(
            db,
            package_id=package_id,
            instruction=instruction,
            reviewer=reviewer,
        )
        db.commit()
        return self.package_review(db, package_id=package.id)

    def rewrite_package(
        self,
        db,
        *,
        package_id: int,
        instruction: str | None = None,
    ) -> dict[str, object]:
        result = self.generation_service.rewrite_frozen_package(db, package_id=package_id, instruction=instruction)
        new_package_id = result.get("site_package_id")
        if isinstance(new_package_id, int):
            result["review"] = self.package_review(db, package_id=new_package_id)
        return result

    def update_asset(
        self,
        db,
        *,
        package_id: int | None,
        key: str,
        content: str,
        scope: str,
    ) -> dict[str, object]:
        text = str(content)
        if scope == "global":
            path = write_global_asset(key, text)
            return {"scope": scope, "key": key, "path": path, "content": text}
        if scope != "package" or package_id is None:
            raise ValueError("package asset updates require package_id")
        package = _package(db, package_id)
        path = write_package_asset(package.package_path, key, text)
        return {"scope": scope, "key": key, "path": path, "content": text}

    def record_production_review(
        self,
        db,
        *,
        package_id: int,
        decision: str,
        reviewer: str | None = None,
        note: str | None = None,
    ) -> dict[str, object]:
        package = record_production_review_decision(
            db,
            package_id=package_id,
            decision=decision,
            reviewer=reviewer,
            note=note,
        )
        db.commit()
        return self.package_review(db, package_id=package.id)

    def approve_autonomy(self, db, *, package_id: int, review_note: str | None = None) -> dict[str, object]:
        package = _package(db, package_id)
        resource_apply = apply_autonomy_resources(db, package=package)
        package = approve_autonomous_package(db, package_id=package_id, review_note=review_note, resource_apply=resource_apply)
        db.commit()
        review = self.package_review(db, package_id=package.id)
        review["autonomy_resource_apply"] = resource_apply
        return review

    def check_autonomy_storage(self, db, *, package_id: int) -> dict[str, object]:
        result = enforce_autonomy_storage_limit(db, package=_package(db, package_id))
        db.commit()
        return result

    def run_autonomy_once(self, db, *, package_id: int) -> dict[str, object]:
        result = run_autonomous_once(db, package=_package(db, package_id))
        db.commit()
        return result


def _package(db, package_id: int) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    return package


__all__ = ["SiteAiReviewService"]
