"""Construct the application-owned authoring service and its startup diagnostic."""

from __future__ import annotations

from aichiver.learning.topic.profile import load_topic_profile
from aichiver.config import Settings
from aichiver.authoring.generation.capabilities import project_direct_authoring_capabilities
from aichiver.authoring.generation.workflow_inputs import SessionScope
from aichiver.authoring.preflight.report import build_site_ai_agent_preflight
from aichiver.authoring.service import AuthoringService
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.exports import CommitExportStore
from aichiver.paths import DEFAULT_PROJECT_ROOT
from aichiver.authoring.execution_policy import ExecutionPolicyRepository


def build_authoring_service(
    *,
    session_scope: SessionScope,
    exports: CommitExportStore,
    layout: PackageLayout,
    settings: Settings,
) -> tuple[AuthoringService, dict[str, object]]:
    capabilities = project_direct_authoring_capabilities(settings, project_root=DEFAULT_PROJECT_ROOT)
    preflight = build_site_ai_agent_preflight(
        adapter=None,
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
        run_root=settings.site_ai_authoring_run_root,
    )
    topic = None
    try:
        profile = load_topic_profile(settings)
        if len(profile.canonical_name.encode("utf-8")) > 4096:
            raise ValueError("authoring subject term is too large")
        topic = profile.canonical_name
    except (OSError, ValueError) as exc:
        preflight["status"] = "not_ready"
        preflight.setdefault("checks", {})["topic_profile_available"] = False
        preflight.setdefault("reasons", []).append(f"authoring topic profile is unavailable: {type(exc).__name__}")
    def execution_policy():
        with session_scope() as db:
            return ExecutionPolicyRepository().read(db)

    service = AuthoringService(
        session_scope=session_scope,
        exports=exports,
        selection_root=layout.state_root / "target-selection",
        run_root=settings.site_ai_authoring_run_root,
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
        direct_capabilities=capabilities,
        llm_config=settings.site_ai_llm,
        turn_timeout_seconds=settings.site_ai_turn_timeout_seconds,
        authoring_subject=topic,
        preflight=preflight,
        execution_policy=execution_policy,
    )
    return service, preflight
