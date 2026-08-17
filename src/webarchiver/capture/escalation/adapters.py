"""Configuration status for optional solver integrations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from webarchiver.settings import Settings

SolverKind = Literal["cloudflare", "captcha"]
SolverStatus = Literal["enabled", "configured", "unavailable"]


@dataclass(frozen=True, slots=True)
class SolverPlugin:
    name: str
    kind: SolverKind
    setting_name: str
    unavailable_reason: str

    def configured(self, settings: Settings) -> bool:
        return _configured_value(settings, self.setting_name) is not None


SOLVER_REGISTRY: tuple[SolverPlugin, ...] = (
    SolverPlugin(
        name="flaresolverr",
        kind="cloudflare",
        setting_name="flaresolverr_endpoint",
        unavailable_reason="flaresolverr_endpoint_not_configured",
    ),
    SolverPlugin(
        name="2captcha",
        kind="captcha",
        setting_name="twocaptcha_api_key",
        unavailable_reason="twocaptcha_api_key_not_configured",
    ),
    SolverPlugin(
        name="capsolver",
        kind="captcha",
        setting_name="capsolver_api_key",
        unavailable_reason="capsolver_api_key_not_configured",
    ),
)


def solver_statuses(settings: Settings) -> dict[str, object]:
    selected = {
        kind: _selected_plugin(settings, kind)
        for kind in ("cloudflare", "captcha")
    }
    plugins = [
        _plugin_status(
            plugin,
            settings=settings,
            selected_plugin=selected[plugin.kind],
        )
        for plugin in SOLVER_REGISTRY
    ]
    return {
        "profile": "webarchiver-solver-registry-v1",
        "selected": {
            kind: plugin.name if plugin is not None else None
            for kind, plugin in selected.items()
        },
        "plugins": plugins,
        "by_kind": {
            "cloudflare": [
                plugin for plugin in plugins if plugin["kind"] == "cloudflare"
            ],
            "captcha": [
                plugin for plugin in plugins if plugin["kind"] == "captcha"
            ],
        },
    }


def _selected_plugin(settings: Settings, kind: SolverKind) -> SolverPlugin | None:
    for plugin in SOLVER_REGISTRY:
        if plugin.kind == kind and plugin.configured(settings):
            return plugin
    return None


def _plugin_status(
    plugin: SolverPlugin,
    *,
    settings: Settings,
    selected_plugin: SolverPlugin | None,
) -> dict[str, object]:
    configured = plugin.configured(settings)
    enabled = configured and selected_plugin == plugin
    status: SolverStatus = (
        "enabled" if enabled else "configured" if configured else "unavailable"
    )
    reason = None
    if status == "configured":
        reason = "configured_but_not_selected"
    elif status == "unavailable":
        reason = plugin.unavailable_reason
    return {
        "name": plugin.name,
        "kind": plugin.kind,
        "status": status,
        "enabled": enabled,
        "configured": configured,
        "reason": reason,
        "setting": plugin.setting_name,
    }


def _configured_value(settings: Settings, name: str) -> str | None:
    value = getattr(settings, name)
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


__all__ = ["SOLVER_REGISTRY", "SolverPlugin", "solver_statuses"]
