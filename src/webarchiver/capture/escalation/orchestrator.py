"""The escalation ladder: one deterministic state machine per capture.

Starting from the apex's learned ``tier_floor`` it fetches, inspects the result,
and either accepts it or escalates: log in, pass a Cloudflare/captcha challenge
(via the configured solver, else a browser), or render in a browser. Everything
learned — cookies, sticky proxy, auth state, the tier floor — is persisted back
to the apex session. All DB work runs in the caller's session and is wrapped so
escalation can never break a capture.

GET is replayable, so the ladder may rotate proxies, log in, solve, and escalate
to a browser. POST is fire-once: it is dispatched exactly once and never
replayed — a transport failure raises ``UnsafePostReplayError`` and a challenge
stops the ladder with the first response preserved.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.budget import charge_active_fetch
from webarchiver.capture.escalation.adapters import (
    select_captcha_solver,
    select_cloudflare_solver,
    solver_enabled,
)
from webarchiver.capture.escalation.captcha import apply_captcha_token
from webarchiver.capture.escalation.credentials import LoginCredential, load_credential
from webarchiver.capture.escalation.detect import (
    detect_captcha,
    detect_cloudflare,
    detect_login_required,
    detect_needs_browser,
)
from webarchiver.capture.escalation.login import attempt_login
from webarchiver.capture.escalation.proxy_pool import ProxyPool
from webarchiver.capture.escalation.session import ApexSessionState, ApexSessionStore
from webarchiver.capture.playwright_capture import capture_with_playwright
from webarchiver.capture.politeness import apex_throttle
from webarchiver.capture.proxy_context import use_capture_session
from webarchiver.db.session import current_trial_schema
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.settings import Settings, get_settings
from webarchiver.storage.shared import get_or_create_apex_domain

_TIERS = ("requests", "browser")


class UnsafePostReplayError(RuntimeError):
    """A POST failed after dispatch and cannot be retried automatically."""


class CaptureOrchestrator:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        browser_transport=capture_with_playwright,
        captcha_token_transport=apply_captcha_token,
        cloudflare_solver=None,
        captcha_solver=None,
    ) -> None:
        self.settings = settings or get_settings()
        self.browser_transport = browser_transport
        self.captcha_token_transport = captcha_token_transport
        self.cloudflare_solver = cloudflare_solver
        self.captcha_solver = captcha_solver

    def capture(self, request, *, requests_transport, db=None) -> CaptureResult:
        """Run one request spec (or a legacy URL string) through the ladder.

        Politeness and slice budgets live here — the one choke point every
        network path crosses (sweep workers, nested routed captures, plan
        runs): the budget is charged before any waiting, then the apex's
        serial slot is held for the run and every send is paced.
        """

        charge_active_fetch()
        apex_key = extract_apex_domain(_capture_request_url(request)) or ""
        throttle = apex_throttle()
        with throttle.session(apex_key):
            # Trial packages may write only to their cloned capture schema. The
            # escalation ladder depends on production-only session, proxy, and
            # credential tables; reading or copying those records would both break
            # isolation and expose production secrets. Execute exactly one plain
            # request transport in a trial instead.
            if (
                current_trial_schema() is not None
                or not self.settings.escalation_enabled
                or not isinstance(db, Session)
            ):
                throttle.wait_turn(apex_key)
                try:
                    return self._single_requests_fetch(request, requests_transport)
                finally:
                    throttle.stamp(apex_key)
            return self._run(db, request, requests_transport, throttle, apex_key)

    # --- ladder -----------------------------------------------------------

    def _run(self, db, request, requests_transport, throttle, apex_key) -> CaptureResult:
        url = _capture_request_url(request)
        apex = get_or_create_apex_domain(db, url)
        if apex is None:
            return self._single_requests_fetch(request, requests_transport)
        db.flush()
        apex_id = apex.id
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        pool = ProxyPool(db, self.settings)
        cf_solver = self.cloudflare_solver if self.cloudflare_solver is not None else select_cloudflare_solver(self.settings)
        captcha_solver = self.captcha_solver if self.captcha_solver is not None else select_captcha_solver(self.settings)
        user_agent = state.user_agent or self.settings.default_user_agent

        proxy = pool.select_for_apex(state)
        proxy_url = proxy.proxy_url if proxy else None
        proxy_id = proxy.id if proxy else None

        tier = state.tier_floor if state.tier_floor in _TIERS else "requests"
        login_attempted = False
        outcome = "blocked"
        challenge_kind = ""
        result: CaptureResult | None = None
        replayable = _capture_request_replayable(request)
        replay_suppressed = False

        for _ in range(self.settings.escalation_max_tiers):
            throttle.wait_turn(apex_key)
            try:
                result = self._fetch(tier, request, requests_transport, state, proxy_url, user_agent)
            except Exception as exc:
                throttle.stamp(apex_key)
                # A POST has an unknown remote outcome after a transport
                # exception. Rotating a proxy or tier would risk issuing the
                # write twice, so fail closed after one dispatch.
                if not replayable:
                    if proxy_id is not None:
                        pool.report_failure(proxy_id)
                    raise UnsafePostReplayError(
                        "POST transport failed and will not be retried"
                    ) from exc

                # Transport/proxy failure: cool down the proxy and fail over to
                # another. With no proxy (or none left) re-raise so the capture
                # fails normally — never silently retry unproxied (IP leak).
                if proxy_id is not None:
                    pool.report_failure(proxy_id)
                    rotated = pool.rotate(state, exclude_id=proxy_id)
                    if rotated is not None:
                        proxy_url, proxy_id = rotated.proxy_url, rotated.id
                        continue
                raise

            throttle.stamp(apex_key)
            self._absorb_cookies(state, result)
            cf = detect_cloudflare(result)
            captcha = detect_captcha(result)
            needs = detect_needs_browser(result)
            needs_login = detect_login_required(result).required or (
                bool(state.flags.get("requires_login")) and state.auth_state != "logged_in"
            )
            if cf.detected:
                state.flags["behind_cloudflare"] = True

            if self._ok(result) and not (cf.detected or captcha.detected or needs.needs_browser or needs_login):
                outcome = "success"
                break

            # Solvers, login, proxy rotation, and a browser tier all require a
            # second request. Preserve the first response and block a POST
            # instead of replaying it.
            if not replayable and (
                needs_login
                or cf.detected
                or captcha.detected
                or needs.needs_browser
            ):
                replay_suppressed = True
                if needs_login:
                    outcome, challenge_kind = "challenge", "login"
                elif cf.detected:
                    outcome, challenge_kind = "challenge", "cloudflare"
                elif captcha.detected:
                    outcome, challenge_kind = "challenge", captcha.kind
                else:
                    outcome, challenge_kind = "blocked", ""
                break

            if needs_login:
                if not login_attempted:
                    login_attempted = True
                    credential = load_credential(db, apex_id)
                    if credential is not None and self._login(state, credential, proxy_url, user_agent):
                        continue
                outcome, challenge_kind = "challenge", "login"
                break

            if cf.detected:
                if solver_enabled(cf_solver) and self._apply_solver(state, cf_solver.solve(url=url, body=result.html or "", proxy_url=proxy_url)):
                    continue
                if tier == "requests" and cf.interactive:
                    tier = state.tier_floor = "browser"
                    continue
                outcome, challenge_kind = "challenge", "cloudflare"
                break

            if captcha.detected:
                state.flags["captcha_provider"] = captcha.kind
                if solver_enabled(captcha_solver) and self._apply_captcha(state, captcha, captcha_solver, url, proxy_url, user_agent):
                    continue
                outcome, challenge_kind = "challenge", captcha.kind
                break

            if needs.needs_browser and tier == "requests":
                tier = state.tier_floor = "browser"
                continue

            outcome = "blocked"
            break

        if proxy_id is not None and result is not None and isinstance(result.metadata, dict):
            result.metadata["proxy_endpoint_id"] = proxy_id

        # Bookkeeping is best-effort: a failure here must not lose the capture.
        try:
            self._record_learning(state, outcome)
            final = self._finalize(
                state,
                result,
                outcome,
                challenge_kind,
                replay_suppressed=replay_suppressed,
            )
            if proxy_id is not None:
                (pool.report_success if final is None else pool.report_failure)(proxy_id)
            if not state.is_default() or store.exists(apex_id):
                store.save(state)
            db.flush()
        except Exception:
            pass
        return result  # type: ignore[return-value]

    # --- tiers & helpers --------------------------------------------------

    @staticmethod
    def _single_requests_fetch(request, requests_transport) -> CaptureResult:
        try:
            return requests_transport(request)
        except Exception as exc:
            if not _capture_request_replayable(request):
                raise UnsafePostReplayError(
                    "POST transport failed and will not be retried"
                ) from exc
            raise

    def _fetch(self, tier: str, request, requests_transport, state: ApexSessionState, proxy_url: str | None, user_agent: str | None) -> CaptureResult:
        url = _capture_request_url(request)
        cookies = state.httpx_cookies() if state.has_cookies() else None
        storage_state = state.cookies if state.has_cookies() else None
        with use_capture_session(proxy_url=proxy_url, cookies=cookies, storage_state=storage_state, user_agent=user_agent):
            if tier == "browser":
                if _capture_request_method(request) == "post":
                    capture_request = getattr(self.browser_transport, "capture_request", None)
                    if not callable(capture_request):
                        raise RuntimeError(
                            "browser transport does not support POST request specs"
                        )
                    return capture_request(request)
                return self.browser_transport(url)
            return requests_transport(request)

    @staticmethod
    def _ok(result: CaptureResult) -> bool:
        return result.status_code is None or 200 <= result.status_code < 400

    @staticmethod
    def _absorb_cookies(state: ApexSessionState, result: CaptureResult) -> None:
        metadata = result.metadata if isinstance(result.metadata, dict) else {}
        state.merge_cookie_list(metadata.get("cookies"))
        state.merge_storage_state(metadata.get("storage_state"))

    @staticmethod
    def _apply_solver(state: ApexSessionState, outcome) -> bool:
        if outcome.solved and outcome.cookies:
            state.merge_cookie_list(outcome.cookies)
            return True
        return False

    def _apply_captcha(self, state, captcha, solver, url: str, proxy_url: str | None, user_agent: str | None) -> bool:
        outcome = solver.solve(url=url, kind=captcha.kind, sitekey=captcha.sitekey, proxy_url=proxy_url)
        if not outcome.solved:
            return False
        if outcome.cookies:
            state.merge_cookie_list(outcome.cookies)
            return True
        if outcome.token:
            applied = self.captcha_token_transport(
                url,
                kind=captcha.kind,
                token=outcome.token,
                storage_state=state.cookies if state.has_cookies() else None,
                proxy_url=proxy_url,
                user_agent=user_agent,
            )
            self._absorb_cookies(state, applied)
            return True
        return False

    def _login(self, state: ApexSessionState, credential: LoginCredential, proxy_url: str | None, user_agent: str | None) -> bool:
        result = attempt_login(
            credential,
            proxy_url=proxy_url,
            cookies=state.httpx_cookies() if state.has_cookies() else None,
            storage_state=state.cookies if state.has_cookies() else None,
            user_agent=user_agent,
        )
        if result.success:
            state.merge_cookie_list(result.cookies)
            state.merge_storage_state(result.storage_state)
            state.auth_state = "logged_in"
            return True
        state.auth_state = "login_failed"
        return False

    def _record_learning(self, state: ApexSessionState, outcome: str) -> None:
        if outcome == "success":
            state.flags.pop("consecutive_block", None)
            state.flags.pop("behind_cloudflare", None)
            if state.tier_floor == "browser":
                successes = state.flags.get("browser_successes", 0) + 1
                if successes >= self.settings.escalation_tier_floor_decay_successes:
                    state.tier_floor = "requests"
                    state.flags.pop("browser_successes", None)
                else:
                    state.flags["browser_successes"] = successes
        else:
            state.flags["consecutive_block"] = state.flags.get("consecutive_block", 0) + 1

    def _finalize(
        self,
        state,
        result,
        outcome,
        challenge_kind,
        *,
        replay_suppressed: bool = False,
    ) -> str | None:
        if outcome == "success":
            return None
        if outcome == "challenge" and challenge_kind == "login":
            state.flags["requires_login"] = True
        self._tag(
            result,
            outcome if outcome == "challenge" else "blocked",
            challenge_kind,
            replay_suppressed=replay_suppressed,
        )
        return "blocked"

    @staticmethod
    def _tag(
        result: CaptureResult,
        outcome: str,
        challenge_kind: str,
        *,
        replay_suppressed: bool = False,
    ) -> None:
        if isinstance(result.metadata, dict):
            result.metadata["escalation"] = {
                "outcome": outcome,
                "challenge_kind": challenge_kind or None,
                **(
                    {"replay_suppressed": True}
                    if replay_suppressed
                    else {}
                ),
            }


def _capture_request_replayable(request: object) -> bool:
    """Only GET may be re-dispatched; POST is fire-once per invocation."""

    return _capture_request_method(request) == "get"


def _capture_request_method(request: object) -> str:
    if isinstance(request, str):
        return "get"
    method = getattr(request, "method", "get")
    return str(method).strip().lower()


def _capture_request_url(request: object) -> str:
    if isinstance(request, str):
        return request
    url = getattr(request, "url", None)
    if not isinstance(url, str) or not url:
        raise TypeError("capture request must be a URL string or expose a non-empty url")
    return url
