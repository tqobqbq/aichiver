"""Evaluator-only rollback diagnostics; never imports a live round environment."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.config import get_settings
from aichiver.db.bootstrap import ensure_default_site_ai_package, ensure_empty_artifact
from aichiver.packages.context.archive import DirectArchive


pytestmark = pytest.mark.integration
ROUND = Path(__file__).parent / "rounds" / "luna6-max-autonomous-r04"


class SqlResultFacade:
    """Convert real PostgreSQL results to the script SDK's result shape."""
    def __init__(self, session):
        self.session = session

    def execute(self, sql, parameters=None):
        result = self.session.execute(text(sql), parameters or {})
        return {"rows": [dict(row) for row in result.mappings()] if result.returns_rows else [],
            "rowcount": result.rowcount}


def candidate_modules():
    name = "_r04_evaluator_candidate"
    package = ModuleType(name)
    package.__path__ = [str(ROUND / "candidate")]
    sys.modules[name] = package
    return tuple(importlib.import_module(name + "." + module) for module in ("schema", "storage", "site"))


def test_r04_storage_observations(postgres_database_engine, tmp_path, monkeypatch, clear_codebook_caches):
    monkeypatch.setenv("AICHIVER_TLDEXTRACT_OFFLINE", "true")
    get_settings.cache_clear()
    schema, storage, site = candidate_modules()
    report = {"profile": "r04-storage-rollback-diagnostics-v1",
        "candidate_commit": "43ac199993984b6fe31c2300e42f45d56a498280",
        "network_requests": [], "database": "isolated disposable PostgreSQL integration database",
        "candidate_modified": False, "production_modified": False, "transaction_rolled_back": False}
    with Session(postgres_database_engine) as db:
        ctx = SimpleNamespace(db=SqlResultFacade(db))
        try:
            schema.ensure_schema(ctx)
            first_detail = {"id": "101", "title": "Original full title", "description": "Original complete description",
                "content": "Lossless primary text\n第二行", "userId": "501", "userName": "Author",
                "createDate": "2026-01-02T03:04:05+09:00", "uploadDate": "2026-01-02T04:05:06+09:00",
                "tags": {"tags": [{"tag": "original-tag"}]}, "seriesNavData": None, "pageCount": 1}
            url = "https://www.pixiv.net/novel/show.php?id=101"
            first = storage.persist_work_detail(ctx, work_family="novel", detail=first_detail, source_url=url, media_items=[])
            edited = {**first_detail, "title": "Edited full title", "description": "Edited complete description",
                "tags": {"tags": [{"tag": "edited-tag"}]}}
            second = storage.persist_work_detail(ctx, work_family="novel", detail=edited, source_url=url, media_items=[])
            versions = [dict(row) for row in db.execute(text("SELECT * FROM pixiv_work_versions ORDER BY version_id")).mappings()]
            version_columns = list(versions[0])
            report["metadata_history"] = {
                "version_count": len(versions), "old_version_retained": first["version_id"] != second["version_id"],
                "version_columns": version_columns,
                "metadata_payload_table_exists": bool(db.scalar(text("SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name LIKE 'pixiv%metadata%'"))),
                "current_title": db.scalar(text("SELECT title FROM pixiv_works WHERE work_id='101'")),
                "current_tags": list(db.scalars(text("SELECT tag_text FROM pixiv_work_tags WHERE work_id='101' ORDER BY ordinal"))),
                "old_metadata_reconstructable": False,
                "reason": "Only the old digest survives; no old title, caption, tags or series relationship is persisted.",
                "text_payload_rows": db.scalar(text("SELECT count(*) FROM pixiv_text_payloads")),
                "body_deduplicated": first["content_sha256"] == second["content_sha256"],
            }
            assert first["version_id"] != second["version_id"]
            assert not {"title", "caption", "tags", "metadata"} & set(version_columns)
            before = dict(db.execute(text("SELECT title,caption,current_version_id,metadata_sha256,content_sha256 FROM pixiv_works WHERE work_id='101'")).mappings().one())
            storage.save_search_page(ctx, query_key="diagnostic", config={"category": "novels", "tag": "diagnostic"},
                page_number=1, total=1, last_page=1, cards=[{"id": "101", "title": "Card title", "description": "Short card caption", "userId": "501"}])
            after = dict(db.execute(text("SELECT title,caption,current_version_id,metadata_sha256,content_sha256 FROM pixiv_works WHERE work_id='101'")).mappings().one())
            report["summary_overwrite"] = {"before": before, "after": after,
                "title_and_caption_overwritten": before["title"] != after["title"] and before["caption"] != after["caption"],
                "version_and_hash_unchanged": all(before[key] == after[key] for key in ("current_version_id", "metadata_sha256", "content_sha256"))}
            assert report["summary_overwrite"]["title_and_caption_overwritten"]
            assert report["summary_overwrite"]["version_and_hash_unchanged"]

            missing = {key: value for key, value in first_detail.items() if key != "content"}
            missing["id"] = "102"
            storage.persist_work_detail(ctx, work_family="novel", detail=missing,
                source_url="https://www.pixiv.net/novel/show.php?id=102", media_items=[])
            report["missing_novel_body"] = dict(db.execute(text(
                "SELECT availability_status,content_sha256,successful_checks FROM pixiv_works WHERE work_id='102'"
            )).mappings().one())
            assert report["missing_novel_body"] == {"availability_status": "available", "content_sha256": "", "successful_checks": 1}

            archive_storage = LocalArtifactStorage(str(tmp_path / "artifacts"))
            ensure_default_site_ai_package(db)
            ensure_empty_artifact(db, storage=archive_storage)
            media_url = "https://i.pximg.net/img-original/evaluator-missing.png"
            class ErrorHttp:
                calls = 0
                def get(self, url, **kwargs):
                    self.calls += 1
                    return FetchedResponse(requested_url=url, request_method="GET", request_body=None,
                        request_content_type=None, body=b"<html>not found</html>", status_code=404,
                        content_type="text/html", final_url=url)
            http = ErrorHttp()
            ctx.archive = DirectArchive(db, http=http, artifact_storage=lambda: archive_storage)
            captured = site._capture_media(ctx, media_url, "https://www.pixiv.net/artworks/201", "original")
            reused = site._capture_media(ctx, media_url, "https://www.pixiv.net/artworks/201", "original")
            archived = ctx.archive.read(url=media_url, capture=captured["capture"])
            report["error_media_cached"] = {"actual_status": archived.status_code,
                "actual_content_type": archived.content_type, "stored_declared_type": captured["media_type"],
                "actual_body": archived.body.decode(), "transport_calls_across_two_observations": http.calls,
                "same_cached_capture": captured["capture"] == reused["capture"],
                "host_capture_threw_on_http_error": False}
            assert archived.status_code == 404 and captured["media_type"] == "image/png" and http.calls == 1
            report["novel_series_default"] = storage._series_values({"seriesId": "301", "title": "Novel series", "order": 1})["series_type"]
        finally:
            db.rollback()
            report["transaction_rolled_back"] = True
            get_settings.cache_clear()
    (ROUND / "storage-diagnostics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
