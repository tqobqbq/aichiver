"""Construct the application-owned authoring service and its startup diagnostic."""

from __future__ import annotations

from aichiver.learning.topic.profile import TopicProfile
from aichiver.config import Settings
from aichiver.authoring.generation.capabilities import project_direct_authoring_capabilities
from aichiver.authoring.generation.workflow_inputs import SessionScope
from aichiver.authoring.preflight.report import build_site_ai_agent_preflight
from aichiver.authoring.service import AuthoringService
from aichiver.authoring.execution import SceneExecutor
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
    topic_profile: TopicProfile | OSError | ValueError,
) -> tuple[AuthoringService, dict[str, object]]:
    capabilities = project_direct_authoring_capabilities(settings, project_root=DEFAULT_PROJECT_ROOT)
    preflight = build_site_ai_agent_preflight(
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
        run_root=settings.site_ai_authoring_run_root,
    )
    topic = topic_profile.canonical_name if isinstance(topic_profile, TopicProfile) else None
    if topic is None:
        preflight["status"] = "not_ready"
        preflight["checks"]["topic_profile_available"] = False
        preflight["reasons"].append(f"authoring topic profile is unavailable: {type(topic_profile).__name__}")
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
        executor=SceneExecutor(execution_policy),
        authoring_subject=topic,
        preflight=preflight,
    )
    return service, preflight
