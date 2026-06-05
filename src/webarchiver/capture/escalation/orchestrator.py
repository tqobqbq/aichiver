"""The escalation ladder: one deterministic state machine per capture.

Starting from the apex's learned ``tier_floor`` it fetches, inspects the result,
and either accepts it or escalates: log in, pass a Cloudflare/captcha challenge
(via the configured solver, else a browser, else a human), or render in a
browser. Everything learned — cookies, sticky proxy, auth state, the tier floor —
is persisted back to the apex session. All DB work runs in the caller's session
and is wrapped so escalation can never break a capture.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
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
from webarchiver.capture.escalation.handoff import park_challenge
from webarchiver.capture.escalation.login import attempt_login
from webarchiver.capture.escalation.proxy_pool import ProxyPool
from webarchiver.capture.escalation.session import ApexSessionState, ApexSessionStore
from webarchiver.capture.playwright_capture import capture_with_playwright
from webarchiver.capture.proxy_context import use_capture_session
from webarchiver.settings import Settings, get_settings
from webarchiver.storage.shared import get_or_create_apex_domain

_TIERS = ("requests", "browser")


class CaptureOrchestrator:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        browser_transport=capture_with_playwright,
        captcha_token_transport=apply_captcha_token,
    ) -> None:
        self.settings = settings or get_settings()
        self.browser_transport = browser_transport
        self.captcha_token_transport = captcha_token_transport

    def capture(self, url: str, *, requests_transport, db=None) -> CaptureResult:
        if not self.settings.escalation_enabled or not isinstance(db, Session):
            return requests_transport(url)
        return self._run(db, url, requests_transport)

    # --- ladder -----------------------------------------------------------

    def _run(self, db, url: str, requests_transport) -> CaptureResult:
        apex = get_or_create_apex_domain(db, url)
        if apex is None:
            return requests_transport(url)
        db.flush()
        apex_id = apex.id
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        pool = ProxyPool(db, self.settings)
        cf_solver = select_cloudflare_solver(self.settings)
        captcha_solver = select_captcha_solver(self.settings)
        user_agent = state.user_agent or self.settings.default_user_agent

        proxy = pool.select_for_apex(state)
        proxy_url = proxy.proxy_url if proxy else None
        proxy_id = proxy.id if proxy else None

        tier = state.tier_floor if state.tier_floor in _TIERS else "requests"
        login_attempted = False
        outcome = "blocked"
        challenge_kind = ""
        result: CaptureResult | None = None

        for _ in range(self.settings.escalation_max_tiers):
            try:
                result = self._fetch(tier, url, requests_transport, state, proxy_url, user_agent)
            except Exception:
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

        # Bookkeeping is best-effort: a failure here must not lose the capture.
        try:
            self._record_learning(state, outcome)
            final = self._finalize(db, url, apex_id, state, result, outcome, challenge_kind)
            if proxy_id is not None:
                (pool.report_success if final is None else pool.report_failure)(proxy_id)
            if not state.is_default() or store.exists(apex_id):
                store.save(state)
            db.flush()
        except Exception:
            pass
        return result  # type: ignore[return-value]

    # --- tiers & helpers --------------------------------------------------

    def _fetch(self, tier: str, url: str, requests_transport, state: ApexSessionState, proxy_url: str | None, user_agent: str | None) -> CaptureResult:
        cookies = state.httpx_cookies() if state.has_cookies() else None
        storage_state = state.cookies if state.has_cookies() else None
        with use_capture_session(proxy_url=proxy_url, cookies=cookies, storage_state=storage_state, user_agent=user_agent):
            if tier == "browser":
                return self.browser_transport(url)
            return requests_transport(url)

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

    def _finalize(self, db, url, apex_id, state, result, outcome, challenge_kind) -> str | None:
        if outcome == "success":
            return None
        if outcome == "challenge" and self.settings.human_handoff_enabled:
            if challenge_kind == "login":
                state.flags["requires_login"] = True
            park_challenge(
                db,
                url=url,
                apex_domain_id=apex_id,
                challenge_kind=challenge_kind or "unknown",
                final_url=getattr(result, "final_url", None),
            )
            self._tag(result, "pending_human", challenge_kind)
            return "pending_human"
        self._tag(result, "blocked", challenge_kind)
        return "blocked"

    @staticmethod
    def _tag(result: CaptureResult, outcome: str, challenge_kind: str) -> None:
        if isinstance(result.metadata, dict):
            result.metadata["escalation"] = {"outcome": outcome, "challenge_kind": challenge_kind or None}
