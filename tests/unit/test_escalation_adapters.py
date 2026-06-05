from __future__ import annotations

from unittest.mock import MagicMock, patch

from webarchiver.capture.escalation import adapters
from webarchiver.settings import Settings


def test_default_registry_returns_noop_and_disabled() -> None:
    settings = Settings()
    cf = adapters.select_cloudflare_solver(settings)
    captcha = adapters.select_captcha_solver(settings)
    assert cf.name == "noop" and captcha.name == "noop"
    assert not adapters.solver_enabled(cf)
    assert not adapters.solver_enabled(captcha)


def test_noop_solver_never_solves() -> None:
    outcome = adapters.NOOP_CAPTCHA.solve(url="https://x", kind="turnstile", sitekey="k", proxy_url=None)
    assert outcome.solved is False
    assert outcome.detail["reason"] == "no_solver_configured"


def test_registry_selects_configured_solvers() -> None:
    cf = adapters.select_cloudflare_solver(Settings(flaresolverr_endpoint="http://fs.local:8191"))
    assert isinstance(cf, adapters.FlareSolverrSolver) and adapters.solver_enabled(cf)

    two = adapters.select_captcha_solver(Settings(twocaptcha_api_key="key"))
    assert isinstance(two, adapters.TwoCaptchaSolver) and adapters.solver_enabled(two)

    cap = adapters.select_captcha_solver(Settings(capsolver_api_key="key"))
    assert isinstance(cap, adapters.CapsolverSolver)


def test_flaresolverr_solve_parses_cookies_without_real_network() -> None:
    solver = adapters.FlareSolverrSolver("http://fs.local:8191/")
    response = MagicMock()
    response.json.return_value = {
        "status": "ok",
        "solution": {"cookies": [{"name": "cf_clearance", "value": "tok", "domain": "example.com", "path": "/"}]},
    }
    with patch("httpx.post", return_value=response) as mock_post:
        outcome = solver.solve(url="https://example.com/", body="just a moment", proxy_url=None)
    assert mock_post.call_args.args[0] == "http://fs.local:8191/v1"
    assert outcome.solved
    assert outcome.cookies[0]["name"] == "cf_clearance"


def test_flaresolverr_solve_returns_unsolved_on_error() -> None:
    solver = adapters.FlareSolverrSolver("http://fs.local:8191")
    with patch("httpx.post", side_effect=RuntimeError("boom")):
        outcome = solver.solve(url="https://example.com/", body="", proxy_url=None)
    assert not outcome.solved
    assert outcome.detail["error"] == "RuntimeError"


def test_polling_captcha_solver_short_circuits_without_sitekey() -> None:
    outcome = adapters.TwoCaptchaSolver("key").solve(url="https://x", kind="recaptcha", sitekey=None, proxy_url=None)
    assert not outcome.solved
    assert outcome.detail["reason"] == "no_sitekey"
