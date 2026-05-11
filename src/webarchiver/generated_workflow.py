from __future__ import annotations
"""Legacy compatibility module.

Prefer importing this workflow from ``webarchiver.application.generated_workflow``.
"""

from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.ai.domain_analysis import analyze_domain
from webarchiver.ai.script_generator import generate_script
from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.application.generated_workflow import GeneratedScriptWorkflow as _GeneratedScriptWorkflow
from webarchiver.application.archive_service import ArchiveService
from webarchiver.router_admin import get_router_map
from webarchiver.application.script_generation import register_generated_script

generate_extractor = generate_script


class GeneratedScriptWorkflow(_GeneratedScriptWorkflow):
    def __init__(
        self,
        *,
        provider: Any | None = None,
        archive_service: ArchiveService | None = None,
        analyze_domain_fn: Callable[[Any, list[dict]], dict] | None = None,
        generate_script_fn: Callable[[Any, dict, list[dict]], dict] | None = None,
        generate_extractor_fn: Callable[[Any, dict, list[dict]], dict] | None = None,
        register_generated_script_fn: Callable[[Session, str], Any] | None = None,
        get_router_map_fn: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        super().__init__(
            provider=provider or ClaudeProvider(),
            archive_service=archive_service or ArchiveService(),
            analyze_domain_fn=analyze_domain_fn or (lambda provider, samples: analyze_domain(provider, samples)),
            generate_script_fn=generate_script_fn
            or generate_extractor_fn
            or (lambda provider, profile, samples: generate_extractor(provider, profile, samples)),
            register_generated_script_fn=register_generated_script_fn
            or (lambda db, script_path: register_generated_script(db, script_path)),
            get_router_map_fn=get_router_map_fn or (lambda: get_router_map()),
        )
