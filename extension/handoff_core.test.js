const test = require("node:test");
const assert = require("node:assert/strict");

const core = require("./handoff_core.js");
const { createHandoffBackground } = require("./background.js");

test("normalizeConfig trims trailing slashes and defaults missing token", () => {
  assert.deepEqual(core.normalizeConfig({ apiBase: "http://localhost:8000///" }), {
    apiBase: "http://localhost:8000",
    token: "",
  });
});

test("cookiePayload builds the submit endpoint and browser cookie body", () => {
  const payload = core.cookiePayload({
    challenge: {
      challenge_id: 17,
      claim_token: "claim-token",
      url: "https://example.com/challenge",
      final_url: "https://example.com/solved",
    },
    userAgent: "UnitTest/1",
    cookies: [
      {
        name: "session",
        value: "abc",
        domain: ".example.com",
        path: "/",
        secure: true,
        httpOnly: true,
        expirationDate: 123,
        sameSite: "lax",
      },
    ],
  });

  assert.equal(payload.endpointPath, "/api/handoff/17/cookies");
  assert.deepEqual(payload.body, {
    claim_token: "claim-token",
    final_url: "https://example.com/solved",
    user_agent: "UnitTest/1",
    cookies: [
      {
        name: "session",
        value: "abc",
        domain: ".example.com",
        path: "/",
        secure: true,
        httpOnly: true,
        expires: 123,
        sameSite: "lax",
      },
    ],
  });
});

test("tab tracking updates are immutable", () => {
  const tabs = { 1: { challenge_id: 1 } };
  const remembered = core.rememberTab(tabs, 2, { challenge_id: 2 });
  const forgotten = core.forgetTab(remembered, 1);

  assert.deepEqual(tabs, { 1: { challenge_id: 1 } });
  assert.deepEqual(remembered, { 1: { challenge_id: 1 }, 2: { challenge_id: 2 } });
  assert.deepEqual(forgotten, { 2: { challenge_id: 2 } });
});

test("background smoke claims a challenge tab and submits solved cookies", async () => {
  const challenge = {
    challenge_id: 42,
    challenge_kind: "cloudflare",
    url: "http://127.0.0.1:18080/challenge",
    final_url: "http://127.0.0.1:18080/solved",
    claim_token: "claim-token",
  };
  const state = {
    local: { apiBase: "http://127.0.0.1:8000/", token: "handoff-token" },
    session: {},
    openedTabs: [],
    removedTabs: [],
    cookieLookups: [],
    fetches: [],
  };
  const chromeApi = {
    storage: {
      local: { get: async () => state.local },
      session: {
        get: async () => state.session,
        set: async (value) => Object.assign(state.session, value),
      },
    },
    tabs: {
      create: async (value) => {
        state.openedTabs.push(value);
        return { id: 7 };
      },
      remove: async (tabId) => state.removedTabs.push(tabId),
    },
    cookies: {
      getAll: async (query) => {
        state.cookieLookups.push(query);
        return [
          {
            name: "cf_clearance",
            value: "solved",
            domain: "127.0.0.1",
            path: "/",
            secure: false,
            httpOnly: true,
            sameSite: "no_restriction",
          },
        ];
      },
    },
  };
  const fetchFn = async (url, options = {}) => {
    state.fetches.push({ url, options });
    if (url.endsWith("/api/handoff/next")) {
      return { status: 200, json: async () => challenge };
    }
    if (url.endsWith("/api/handoff/42/cookies")) {
      return { status: 200, json: async () => ({ status: "solved", resumed: true }) };
    }
    throw new Error(`unexpected fetch ${url}`);
  };
  const background = createHandoffBackground({
    chromeApi,
    fetchFn,
    navigatorObj: { userAgent: "ChallengeSmoke/1.0" },
  });

  const claimed = await background.pollOnce();
  assert.equal(claimed.ok, true);
  assert.equal(claimed.claimed, true);
  assert.deepEqual(state.openedTabs, [{ url: challenge.url, active: true }]);
  assert.equal(state.session.tabs[7].challenge_id, 42);

  await background.submitSolved(7, state.session.tabs[7]);
  assert.deepEqual(state.cookieLookups, [{ url: challenge.final_url }]);
  assert.deepEqual(state.removedTabs, [7]);
  assert.deepEqual(state.session.tabs, {});

  const submit = state.fetches[1];
  assert.equal(submit.url, "http://127.0.0.1:8000/api/handoff/42/cookies");
  assert.equal(submit.options.method, "POST");
  assert.equal(submit.options.headers.Authorization, "Bearer handoff-token");
  assert.deepEqual(JSON.parse(submit.options.body), {
    claim_token: "claim-token",
    final_url: "http://127.0.0.1:18080/solved",
    user_agent: "ChallengeSmoke/1.0",
    cookies: [
      {
        name: "cf_clearance",
        value: "solved",
        domain: "127.0.0.1",
        path: "/",
        secure: false,
        httpOnly: true,
        sameSite: "no_restriction",
      },
    ],
  });
});
