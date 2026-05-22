from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.discovery_observations import record_topic_link_observation
from webarchiver.governance import GovernanceService
from webarchiver.script_helpers import (
    get_or_create_content_type_code,
    get_or_create_method_code,
    get_or_create_scheme_code,
)
from webarchiver.shared_storage import (
    get_or_create_apex_domain,
    get_or_create_full_domain,
    get_or_create_url,
    consume_pending_network_response,
    ingest_discovered_url,
    store_get_artifact,
    store_post_artifact,
    store_pending_network_response,
)


@dataclass(slots=True)
class ScriptContext:
    db: Session
    script_id: int
    workspace_id: int = 0

    def get_script(self) -> CrawlerScript | None:
        return self.db.query(CrawlerScript).filter(CrawlerScript.id == self.script_id).one_or_none()

    def can_enable_real_ddl(self) -> bool:
        return GovernanceService().can_enable_ddl(self.db, self.script_id)

    def trial_summary(self) -> dict[str, object]:
        return GovernanceService().get_trial_summary(self.db, self.script_id)

    def record_trial(self, *, capture_kind: str, capture_id: int | None, success: bool, self_validation_passed: bool, validation_report_json: dict | None):
        return GovernanceService().record_trial(
            self.db,
            self.script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
        )

    def scheme_code(self, value: str) -> int:
        return get_or_create_scheme_code(self.db, value)

    def method_code(self, value: str) -> int:
        return get_or_create_method_code(self.db, value)

    def content_type_code(self, value: str) -> int:
        return get_or_create_content_type_code(self.db, value)

    def get_or_create_apex_domain(self, url: str):
        return get_or_create_apex_domain(self.db, url)

    def get_or_create_full_domain(self, url: str):
        return get_or_create_full_domain(self.db, url)

    def get_or_create_url(self, url: str, method_name: str = "get"):
        return get_or_create_url(self.db, url, method_name)

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        return ingest_discovered_url(self.db, url, method_name)

    def record_topic_link_observation(
        self,
        *,
        source_url_id: int | None = None,
        target_url_id: int | None = None,
        source_url: str,
        target_url: str,
        anchor_text: str | None,
        surrounding_text: str | None,
        dom_region: str | None,
        score_json: dict | None = None,
    ):
        return record_topic_link_observation(
            self.db,
            source_url_id=source_url_id,
            target_url_id=target_url_id,
            source_url=source_url,
            target_url=target_url,
            anchor_text=anchor_text,
            surrounding_text=surrounding_text,
            dom_region=dom_region,
            score_json=score_json,
        )

    def store_pending_network_response(
        self,
        *,
        url_id: int,
        url: str,
        method_name: str,
        body: bytes,
        content_type: str | None,
        status_code: int | None,
        headers: dict | None,
        source_capture_kind: str,
        source_capture_id: int,
    ):
        return store_pending_network_response(
            self.db,
            url_id=url_id,
            url=url,
            method_name=method_name,
            body=body,
            content_type=content_type,
            status_code=status_code,
            headers=headers,
            source_capture_kind=source_capture_kind,
            source_capture_id=source_capture_id,
        )

    def consume_pending_network_response(self, url: str, method_name: str = "get"):
        return consume_pending_network_response(self.db, url, method_name)
    def store_get_artifact(self, data: bytes, content_type: str | None):
        return store_get_artifact(self.db, data, content_type)

    def store_post_artifact(self, data: bytes, content_type: str | None):
        return store_post_artifact(self.db, data, content_type)
