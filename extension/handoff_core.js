function normalizeApiBase(apiBase) {
  return (apiBase || "").replace(/\/+$/, "");
}

function normalizeConfig(config) {
  return { apiBase: normalizeApiBase(config.apiBase), token: config.token || "" };
}

function cookiePayload({ challenge, cookies, userAgent }) {
  const target = challenge.final_url || challenge.url;
  return {
    endpointPath: `/api/handoff/${challenge.challenge_id}/cookies`,
    body: {
      claim_token: challenge.claim_token,
      final_url: target,
      user_agent: userAgent,
      cookies: cookies.map((cookie) => ({
        name: cookie.name,
        value: cookie.value,
        domain: cookie.domain,
        path: cookie.path,
        secure: cookie.secure,
        httpOnly: cookie.httpOnly,
        expires: cookie.expirationDate,
        sameSite: cookie.sameSite,
      })),
    },
  };
}

function rememberTab(tabs, tabId, challenge) {
  return { ...tabs, [tabId]: challenge };
}

function forgetTab(tabs, tabId) {
  const next = { ...tabs };
  delete next[tabId];
  return next;
}

const HandoffCore = { normalizeApiBase, normalizeConfig, cookiePayload, rememberTab, forgetTab };

if (typeof module !== "undefined") module.exports = HandoffCore;
