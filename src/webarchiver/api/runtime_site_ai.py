from __future__ import annotations

from pathlib import Path

from webarchiver.api.review_dossier import package_review_payload, package_summary
from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.package_governance import approve_candidate_package, reject_candidate_package
from webarchiver.site_ai.review_governance import record_human_instruction, record_production_review_decision
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

# Read-only console browsing limits: packages are small (a handful of scripts,
# notes and review logs), so these bounds only guard against pathological dirs.
_MAX_LISTED_FILES = 500
_MAX_FILE_BYTES = 2_000_000


class SiteAiReviewService:
    def __init__(self, *, generation_service: SiteAiCrawlerGenerationService | None = None) -> None:
        self.generation_service = generation_service or SiteAiCrawlerGenerationService()

    def list_packages(
        self,
        db,
        *,
        status: str | None = None,
        before_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, object]:
        query = db.query(SiteAiPackage)
        if status:
            query = query.filter(SiteAiPackage.status == status)
        if before_id is not None:
            query = query.filter(SiteAiPackage.id < before_id)
        page_limit = max(1, min(int(limit), 200))
        rows = query.order_by(SiteAiPackage.id.desc()).limit(page_limit + 1).all()
        page = rows[:page_limit]
        return {
            "items": [package_summary(db, package) for package in page],
            "has_more": len(rows) > page_limit,
            "next_cursor": page[-1].id if len(rows) > page_limit and page else None,
        }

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

    def list_package_files(self, db, *, package_id: int) -> dict[str, object]:
        package = _package(db, package_id)
        root = _package_root(package)
        files: list[dict[str, object]] = []
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                files.append({"path": relative, "size": path.stat().st_size})
                if len(files) >= _MAX_LISTED_FILES:
                    break
        return {
            "package_id": package.id,
            "package_path": package.package_path,
            "items": files,
        }

    def read_package_file(self, db, *, package_id: int, relative_path: str) -> dict[str, object]:
        package = _package(db, package_id)
        root = _package_root(package)
        target = _safe_package_file(root, relative_path)
        if target is None or target.is_symlink() or not target.is_file():
            raise LookupError(f"package file not found: {relative_path}")
        raw = target.read_bytes()
        truncated = len(raw) > _MAX_FILE_BYTES
        text = raw[:_MAX_FILE_BYTES].decode("utf-8", errors="replace")
        return {
            "package_id": package.id,
            "path": target.relative_to(root).as_posix(),
            "size": len(raw),
            "truncated": truncated,
            "content": text,
        }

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


def _package(db, package_id: int) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    return package


def _package_root(package: SiteAiPackage) -> Path:
    return Path(package.package_path).expanduser().resolve(strict=False)


def _safe_package_file(root: Path, relative_path: str) -> Path | None:
    """Resolve a browse path strictly inside the package dir (no traversal)."""
    candidate = Path(relative_path)
    if candidate.is_absolute() or any(part in ("..", "") for part in candidate.parts):
        return None
    resolved = (root / candidate).resolve(strict=False)
    if resolved == root or root not in resolved.parents:
        return None
    return resolved


__all__ = ["SiteAiReviewService"]
