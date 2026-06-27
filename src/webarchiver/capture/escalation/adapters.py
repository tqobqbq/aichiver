"""Pluggable Cloudflare / captcha solver adapters.

All solvers are OFF by default: the registry returns a no-op unless an endpoint
or API key is configured, and the ladder only enters a solver tier when
:func:`solver_enabled` is true. Concrete adapters import ``httpx`` lazily inside
``solve`` so an unconfigured deployment (and the test suite) never touches the
network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Callable
from typing import Literal, Protocol, runtime_checkable

from webarchiver.settings import Settings

SolverKind = Literal["cloudflare", "captcha"]
SolverStatus = Literal["enabled", "configured", "unavailable"]


@dataclass(frozen=True, slots=True)
class SolveOutcome:
    solved: bool
    cookies: list[dict] = field(default_factory=list)
    token: str | None = None
    detail: dict = field(default_factory=dict)


@runtime_checkable
class CloudflareSolver(Protocol):
    name: str

    def solve(self, *, url: str, body: str, proxy_url: str | None) -> SolveOutcome: ...


@runtime_checkable
class CaptchaSolver(Protocol):
    name: str

    def solve(self, *, url: str, kind: str, sitekey: str | None, proxy_url: str | None) -> SolveOutcome: ...


class NoopSolver:
    """Default solver: never solves. Keeps the ladder honest when nothing is
    configured (the page is then escalated to a human)."""

    name = "noop"

    def solve(self, **_kwargs) -> SolveOutcome:
        return SolveOutcome(False, detail={"reason": "no_solver_configured"})


@dataclass(frozen=True, slots=True)
class SolverPlugin:
    name: str
    kind: SolverKind
    setting_name: str
    unavailable_reason: str
    build: Callable[[Settings], object]

    def configured(self, settings: Settings) -> bool:
        return _configured_value(settings, self.setting_name) is not None


NOOP_CLOUDFLARE = NoopSolver()
NOOP_CAPTCHA = NoopSolver()


def solver_enabled(solver: object) -> bool:
    return getattr(solver, "name", "noop") != "noop"


class FlareSolverrSolver:
    """Self-hosted FlareSolverr proxy for Cloudflare interstitials."""

    name = "flaresolverr"

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint.rstrip("/")

    def solve(self, *, url: str, body: str, proxy_url: str | None) -> SolveOutcome:
        import httpx

        payload: dict[str, object] = {"cmd": "request.get", "url": url, "maxTimeout": 60000}
        if proxy_url:
            payload["proxy"] = {"url": proxy_url}
        try:
            response = httpx.post(f"{self.endpoint}/v1", json=payload, timeout=90.0)
            data = response.json()
        except Exception as exc:  # network/parse failure -> escalate to human
            return SolveOutcome(False, detail={"error": type(exc).__name__})
        solution = data.get("solution") if isinstance(data, dict) else None
        if not isinstance(solution, dict) or data.get("status") != "ok":
            return SolveOutcome(False, detail={"reason": "flaresolverr_no_solution"})
        cookies = [
            {"name": c.get("name"), "value": c.get("value", ""), "domain": c.get("domain", ""), "path": c.get("path", "/")}
            for c in solution.get("cookies", [])
            if isinstance(c, dict) and c.get("name")
        ]
        return SolveOutcome(bool(cookies), cookies=cookies, detail={"via": "flaresolverr"})


class _PollingCaptchaSolver:
    """Shared submit/poll loop for token-returning captcha services."""

    name = "captcha"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def solve(self, *, url: str, kind: str, sitekey: str | None, proxy_url: str | None) -> SolveOutcome:
        if not sitekey:
            return SolveOutcome(False, detail={"reason": "no_sitekey"})
        try:
            return self._solve(url=url, kind=kind, sitekey=sitekey, proxy_url=proxy_url)
        except Exception as exc:
            return SolveOutcome(False, detail={"error": type(exc).__name__})

    def _solve(self, *, url: str, kind: str, sitekey: str, proxy_url: str | None) -> SolveOutcome:  # pragma: no cover - network
        raise NotImplementedError


class TwoCaptchaSolver(_PollingCaptchaSolver):
    name = "2captcha"

    def _solve(self, *, url: str, kind: str, sitekey: str, proxy_url: str | None) -> SolveOutcome:  # pragma: no cover - network
        import time

        import httpx

        method = {"recaptcha": "userrecaptcha", "hcaptcha": "hcaptcha", "turnstile": "turnstile"}.get(kind, "userrecaptcha")
        submit = httpx.get(
            "https://2captcha.com/in.php",
            params={"key": self.api_key, "method": method, "googlekey": sitekey, "sitekey": sitekey, "pageurl": url, "json": 1},
            timeout=30.0,
        ).json()
        if submit.get("status") != 1:
            return SolveOutcome(False, detail={"reason": "submit_failed"})
        request_id = submit["request"]
        for _ in range(24):
            time.sleep(5)
            poll = httpx.get(
                "https://2captcha.com/res.php",
                params={"key": self.api_key, "action": "get", "id": request_id, "json": 1},
                timeout=30.0,
            ).json()
            if poll.get("status") == 1:
                return SolveOutcome(True, token=str(poll["request"]), detail={"via": "2captcha"})
            if poll.get("request") != "CAPCHA_NOT_READY":
                return SolveOutcome(False, detail={"reason": str(poll.get("request"))})
        return SolveOutcome(False, detail={"reason": "timeout"})


class CapsolverSolver(_PollingCaptchaSolver):
    name = "capsolver"

    def _solve(self, *, url: str, kind: str, sitekey: str, proxy_url: str | None) -> SolveOutcome:  # pragma: no cover - network
        import time

        import httpx

        task_type = {
            "recaptcha": "ReCaptchaV2TaskProxyLess",
            "hcaptcha": "HCaptchaTaskProxyLess",
            "turnstile": "AntiTurnstileTaskProxyLess",
        }.get(kind, "ReCaptchaV2TaskProxyLess")
        created = httpx.post(
            "https://api.capsolver.com/createTask",
            json={"clientKey": self.api_key, "task": {"type": task_type, "websiteURL": url, "websiteKey": sitekey}},
            timeout=30.0,
        ).json()
        task_id = created.get("taskId")
        if not task_id:
            return SolveOutcome(False, detail={"reason": "create_failed"})
        for _ in range(24):
            time.sleep(5)
            poll = httpx.post(
                "https://api.capsolver.com/getTaskResult",
                json={"clientKey": self.api_key, "taskId": task_id},
                timeout=30.0,
            ).json()
            if poll.get("status") == "ready":
                solution = poll.get("solution", {})
                token = solution.get("token") or solution.get("gRecaptchaResponse")
                return SolveOutcome(bool(token), token=token, detail={"via": "capsolver"})
        return SolveOutcome(False, detail={"reason": "timeout"})


SOLVER_REGISTRY: tuple[SolverPlugin, ...] = (
    SolverPlugin(
        name="flaresolverr",
        kind="cloudflare",
        setting_name="flaresolverr_endpoint",
        unavailable_reason="flaresolverr_endpoint_not_configured",
        build=lambda settings: FlareSolverrSolver(_configured_value(settings, "flaresolverr_endpoint") or ""),
    ),
    SolverPlugin(
        name="2captcha",
        kind="captcha",
        setting_name="twocaptcha_api_key",
        unavailable_reason="twocaptcha_api_key_not_configured",
        build=lambda settings: TwoCaptchaSolver(_configured_value(settings, "twocaptcha_api_key") or ""),
    ),
    SolverPlugin(
        name="capsolver",
        kind="captcha",
        setting_name="capsolver_api_key",
        unavailable_reason="capsolver_api_key_not_configured",
        build=lambda settings: CapsolverSolver(_configured_value(settings, "capsolver_api_key") or ""),
    ),
)


def select_cloudflare_solver(settings: Settings) -> CloudflareSolver:
    return _select_solver(settings, kind="cloudflare", noop=NOOP_CLOUDFLARE)


def select_captcha_solver(settings: Settings) -> CaptchaSolver:
    return _select_solver(settings, kind="captcha", noop=NOOP_CAPTCHA)


def solver_statuses(settings: Settings) -> dict[str, object]:
    selected = {kind: _selected_plugin(settings, kind) for kind in ("cloudflare", "captcha")}
    plugins = [_plugin_status(plugin, settings=settings, selected_plugin=selected[plugin.kind]) for plugin in SOLVER_REGISTRY]
    return {
        "profile": "webarchiver-solver-registry-v1",
        "selected": {kind: plugin.name if plugin is not None else None for kind, plugin in selected.items()},
        "plugins": plugins,
        "by_kind": {
            "cloudflare": [plugin for plugin in plugins if plugin["kind"] == "cloudflare"],
            "captcha": [plugin for plugin in plugins if plugin["kind"] == "captcha"],
        },
    }


def _select_solver(settings: Settings, *, kind: SolverKind, noop: object):
    plugin = _selected_plugin(settings, kind)
    return plugin.build(settings) if plugin is not None else noop


def _selected_plugin(settings: Settings, kind: SolverKind) -> SolverPlugin | None:
    for plugin in SOLVER_REGISTRY:
        if plugin.kind == kind and plugin.configured(settings):
            return plugin
    return None


def _plugin_status(plugin: SolverPlugin, *, settings: Settings, selected_plugin: SolverPlugin | None) -> dict[str, object]:
    configured = plugin.configured(settings)
    enabled = configured and selected_plugin == plugin
    status: SolverStatus = "enabled" if enabled else "configured" if configured else "unavailable"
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


__all__ = [
    "CaptchaSolver",
    "CapsolverSolver",
    "CloudflareSolver",
    "FlareSolverrSolver",
    "NOOP_CAPTCHA",
    "NOOP_CLOUDFLARE",
    "NoopSolver",
    "SOLVER_REGISTRY",
    "SolveOutcome",
    "SolverPlugin",
    "TwoCaptchaSolver",
    "select_captcha_solver",
    "select_cloudflare_solver",
    "solver_enabled",
    "solver_statuses",
]
