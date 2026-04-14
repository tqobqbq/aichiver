from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.ai.domain_analysis import analyze_domain
from webarchiver.ai.extractor_generator import generate_extractor
from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.router_admin import get_router_map
from webarchiver.script_generation import register_generated_script_for_domain, register_generated_script
from webarchiver.service import ArchiveService


class GeneratedScriptWorkflow:
    def __init__(self) -> None:
        self.provider = ClaudeProvider()
        self.archive_service = ArchiveService()

    def create_and_optionally_trial(
        self,
        db: Session,
        *,
        samples: list[dict],
        suggested_script_name: str | None = None,
        apex_domain: str | None = None,
        trial_urls: list[str] | None = None,
    ) -> dict[str, object]:
        profile = analyze_domain(self.provider, samples)
        if suggested_script_name:
            profile["suggested_script_name"] = suggested_script_name
        generation = generate_extractor(self.provider, profile, samples)
        if apex_domain:
            script = register_generated_script_for_domain(db, generation["script_path"], apex_domain)
        else:
            script = register_generated_script(db, generation["script_path"])
        evaluation = self.provider.evaluate(
            archive_service=self.archive_service,
            db=db,
            script_id=script.id,
            trial_urls=trial_urls,
        )
        router_map = get_router_map()
        return {
            "profile": profile,
            "generation": generation,
            "evaluation": evaluation,
            "registration": {
                "script_id": script.id,
                "status": script.status.value,
                "router_registered": bool(apex_domain and router_map.get(apex_domain)),
                "router_target": router_map.get(apex_domain) if apex_domain else None,
            },
            "script_id": script.id,
            "script_path": generation["script_path"],
            "script_name": generation["script_name"],
            "status": script.status.value,
        }
