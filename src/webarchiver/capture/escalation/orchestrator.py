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

from datetime import UTC, datetime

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
from webarchiver.capture.global_politeness import canonical_apex_hostname
from webarchiver.capture.politeness import RateLimitDeferred, apex_throttle
from webarchiver.capture.proxy_context import use_capture_session
from webarchiver.capture.request_cost import (
    request_cost_for_kind,
    request_cost_for_url,
    validate_request_cost,
)
from webarchiver.db.session import current_trial_schema
from webarchiver.script_runtime.contracts import CaptureDeferred, RateLimitDecision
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
        rate_limit_reserve=None,
        rate_limit_windows=None,
    ) -> None:
        self.settings = settings or get_settings()
        self.browser_transport = browser_transport
        self.captcha_token_transport = captcha_token_transport
        self.cloudflare_solver = cloudflare_solver
        self.captcha_solver = captcha_solver
        self.rate_limit_windows = rate_limit_windows
        self.rate_limit_reserve = rate_limit_reserve or self._platform_rate_limit_reserve

    def _platform_rate_limit_reserve(
        self,
        apex_hostname: str,
        *,
        url: str,
        cost: int,
    ) -> RateLimitDecision:
        _ = url
        return apex_throttle().reserve(
            apex_hostname,
            self.rate_limit_windows,
            cost=cost,
        )

    def capture(
        self,
        request,
        *,
        requests_transport,
        db=None,
        request_kind: str | None = None,
        request_cost: int | None = None,
    ) -> CaptureResult:
        """Run one request spec (or a legacy URL string) through the ladder.

        Passive capture paths reserve one database-coordinated fixed-window cost
        immediately before each ladder transport attempt. Document intent
        costs 10 and a known non-document costs 1 unless the request provides
        an explicit kind/cost. A denial prevents that attempt and raises
        :class:`RateLimitDeferred`, so the frontier can put the item back into
        its round without recording a capture failure.
        For replayable GET, an earlier tier may already have been sent; deferral
        and later reselection can therefore repeat that first request. POST is
        fire-once and never advances to a second transport attempt.
        """

        charge_active_fetch()
        url = _capture_request_url(request)
        apex_hostname = canonical_apex_hostname(url)
        admission_cost = _capture_request_cost(
            request,
            url=url,
            request_kind=request_kind,
            request_cost=request_cost,
        )
        trial_bound = current_trial_schema() is not None
        apex = None
        if isinstance(db, Session) and not trial_bound:
            apex = get_or_create_apex_domain(db, url)
            if apex is not None:
                db.flush()

        # Trial packages may write only to their cloned capture schema. The
        # escalation ladder depends on production-only session, proxy, and
        # credential tables; reading or copying those records would both break
        # isolation and expose production secrets. Execute exactly one plain
        # request transport in a trial instead.
        if (
            trial_bound
            or not self.settings.escalation_enabled
            or not isinstance(db, Session)
        ):
            self._reserve_rate_limit(
                apex_hostname,
                url=url,
                cost=admission_cost,
            )
            return self._single_requests_fetch(request, requests_transport)
        if apex is None:
            self._reserve_rate_limit(
                apex_hostname,
                url=url,
                cost=admission_cost,
            )
            return self._single_requests_fetch(request, requests_transport)
        return self._run(
            db,
            request,
            requests_transport,
            apex,
            request_cost=admission_cost,
        )

    # --- ladder -----------------------------------------------------------

    def _reserve_rate_limit(
        self,
        apex_hostname: str,
        *,
        url: str,
        cost: int,
        sent_count: int = 0,
    ) -> None:
        decision = self.rate_limit_reserve(apex_hostname, url=url, cost=cost)
        # ``True`` remains an explicit injection seam for tests/embedding.
        # Production script constructors use the platform callback above.
        if decision is True:
            return
        if decision is False:
            raise TypeError(
                "rate_limit_reserve must return True to allow or a "
                "RateLimitDecision to deny"
            )
        if not isinstance(decision, RateLimitDecision):
            raise TypeError(
                "rate_limit_reserve must return True or RateLimitDecision"
            )
        if not decision.allowed:
            raise RateLimitDeferred(decision, sent_count)

    def _run(
        self,
        db,
        request,
        requests_transport,
        apex,
        *,
        request_cost: int,
    ) -> CaptureResult:
        url = _capture_request_url(request)
        apex_id = apex.id
        apex_hostname = canonical_apex_hostname(url)
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        pool = ProxyPool(db, self.settings)
        cf_solver = self.cloudflare_solver if self.cloudflare_solver is not None else select_cloudflare_solver(self.settings)
        captcha_solver = self.captcha_solver if self.captcha_solver is not None else select_captcha_solver(self.settings)
        user_agent = state.user_agent or self.settings.default_user_agent

        selection_now = datetime.now(UTC)
        selection = pool.select_for_capture(state, now=selection_now)
        if selection.disposition == "deferred":
            assert selection.retry_at is not None
            # The pool is configured but temporarily exhausted.  Deferring
            # preserves the selected URL without silently dispatching it from
            # the host's direct address.
            raise CaptureDeferred(
                reason="proxy_pool_cooldown",
                not_before=selection.retry_at,
            )
        proxy = selection.candidate
        proxy_url = proxy.proxy_url if proxy else None
        proxy_id = proxy.id if proxy else None

        tier = state.tier_floor if state.tier_floor in _TIERS else "requests"
        login_attempted = False
        outcome = "blocked"
        challenge_kind = ""
        result: CaptureResult | None = None
        replayable = _capture_request_replayable(request)
        replay_suppressed = False
        sent_count = 0

        for _ in range(self.settings.escalation_max_tiers):
            self._reserve_rate_limit(
                apex_hostname,
                url=url,
                cost=request_cost,
                sent_count=sent_count,
            )
            # Count attempts at the dispatch boundary: a transport exception
            # can still mean the remote request was sent before the failure.
            sent_count += 1
            try:
                result = self._fetch(tier, request, requests_transport, state, proxy_url, user_agent)
            except Exception as exc:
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


def _capture_request_cost(
    request: object,
    *,
    url: str,
    request_kind: str | None,
    request_cost: int | None,
) -> int:
    explicit_cost = (
        request_cost
        if request_cost is not None
        else getattr(request, "request_cost", None)
    )
    if explicit_cost is not None:
        return validate_request_cost(explicit_cost)
    explicit_kind = (
        request_kind
        if request_kind is not None
        else getattr(request, "request_kind", None)
    )
    return (
        request_cost_for_kind(explicit_kind)
        if explicit_kind is not None
        else request_cost_for_url(url)
    )
