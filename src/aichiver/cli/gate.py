from __future__ import annotations

from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.archive.artifacts.factory import build_artifact_storage
from aichiver.authoring.preflight.report import build_site_ai_agent_preflight
from aichiver.config import get_settings
from aichiver.db.session import SessionLocal
from aichiver.learning.policy import PolicyError, load_topic_learning_policy
from aichiver.learning.reference import load_reference_sample
from aichiver.learning.topic.profile import load_topic_profile


def build_productization_gate() -> dict[str, object]:
    """The offline check: storage and execution audits, the no-model authoring
    preflight and the topic configuration files. Only execution gates the exit status."""

    settings = get_settings()
    with SessionLocal() as db:
        readiness = build_readiness_snapshot(db, storage=build_artifact_storage(), deep=True)
    authoring = build_site_ai_agent_preflight(
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
        run_root=settings.site_ai_authoring_run_root,
    )
    configuration_errors: dict[str, str] = {}
    try:
        load_topic_profile(settings)
    except (OSError, ValueError) as exc:
        configuration_errors["topic_profile"] = str(exc)
    try:
        load_topic_learning_policy()
    except PolicyError as exc:
        configuration_errors["topic_learning_policy"] = str(exc)
    if settings.topic_reference_path:
        try:
            load_reference_sample(settings.topic_reference_path)
        except Exception as exc:  # a damaged archive fails in several ways; serve treats them alike
            configuration_errors["topic_reference_sample"] = str(exc)
    return {
        "status": readiness["execution_readiness"]["status"],
        "degraded": authoring.get("status") != "ready" or bool(configuration_errors),
        "execution_readiness": readiness,
        "authoring": authoring,
        "configuration_errors": configuration_errors,
    }


__all__ = ["build_productization_gate"]
