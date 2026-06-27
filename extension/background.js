// WebArchiver human-handoff companion — service worker.
//
// Polls the crawler for parked challenges, opens each in a real tab, and once a
// person solves it (content.js banner button, or auto-detected captcha token)
// captures the page's cookies and posts them back so the crawl resumes.

if (typeof importScripts === "function") importScripts("handoff_core.js");
if (typeof HandoffCore === "undefined" && typeof require === "function") {
  var HandoffCore = require("./handoff_core.js");
}

const POLL_ALARM = "wa-handoff-poll";
if (typeof chrome !== "undefined") {
  const HandoffBackground = createHandoffBackground({
    chromeApi: chrome,
    fetchFn: fetch,
    navigatorObj: navigator,
  });

  chrome.runtime.onInstalled.addListener(HandoffBackground.schedulePoll);
  chrome.runtime.onStartup.addListener(HandoffBackground.schedulePoll);
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === POLL_ALARM) HandoffBackground.pollOnce();
  });

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    (async () => {
      const tabId = sender.tab && sender.tab.id;
      if (message.type === "poll-now") {
        sendResponse(await HandoffBackground.pollOnce());
        return;
      }
      const tabs = await HandoffBackground.trackedTabs();
      if (message.type === "whoami") {
        sendResponse({ challenge: tabs[tabId] || null });
        return;
      }
      if (message.type === "solved" && tabs[tabId]) {
        await HandoffBackground.submitSolved(tabId, tabs[tabId]);
      }
      sendResponse({ ok: true });
    })();
    return true; // keep the message channel open for the async response
  });

  chrome.tabs.onRemoved.addListener(async (tabId) => {
    const tabs = await HandoffBackground.trackedTabs();
    if (tabs[tabId]) await chrome.storage.session.set({ tabs: HandoffCore.forgetTab(tabs, tabId) });
  });
}

function createHandoffBackground({ chromeApi, fetchFn, navigatorObj }) {
  function schedulePoll() {
    chromeApi.alarms.create(POLL_ALARM, { periodInMinutes: 0.5 });
  }

  async function getConfig() {
    const { apiBase, token } = await chromeApi.storage.local.get(["apiBase", "token"]);
    return HandoffCore.normalizeConfig({ apiBase, token });
  }

  async function trackedTabs() {
    return (await chromeApi.storage.session.get("tabs")).tabs || {};
  }

  async function pollOnce() {
    const { apiBase, token } = await getConfig();
    if (!apiBase || !token) return { ok: false, reason: "not_configured" };
    let response;
    try {
      response = await fetchFn(`${apiBase}/api/handoff/next`, { headers: { Authorization: `Bearer ${token}` } });
    } catch (error) {
      return { ok: false, reason: String(error) };
    }
    if (response.status === 204) return { ok: true, claimed: false };
    if (response.status !== 200) return { ok: false, reason: `http_${response.status}` };
    const challenge = await response.json();
    const tab = await chromeApi.tabs.create({ url: challenge.url, active: true });
    await chromeApi.storage.session.set({ tabs: HandoffCore.rememberTab(await trackedTabs(), tab.id, challenge) });
    return { ok: true, claimed: true, challenge };
  }

  async function submitSolved(tabId, challenge) {
    const { apiBase, token } = await getConfig();
    if (!apiBase || !token) return;
    const target = challenge.final_url || challenge.url;
    const payload = HandoffCore.cookiePayload({
      challenge,
      cookies: await chromeApi.cookies.getAll({ url: target }),
      userAgent: navigatorObj.userAgent,
    });
    try {
      await fetchFn(`${apiBase}${payload.endpointPath}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify(payload.body),
      });
    } catch (error) {
      // Leave the tab open so the operator can retry; the claim will expire and re-queue.
      return;
    }
    const tabs = await trackedTabs();
    await chromeApi.storage.session.set({ tabs: HandoffCore.forgetTab(tabs, tabId) });
    try {
      await chromeApi.tabs.remove(tabId);
    } catch (error) {
      /* tab already closed */
    }
  }

  return { schedulePoll, pollOnce, submitSolved, trackedTabs };
}

if (typeof module !== "undefined") module.exports = { createHandoffBackground };
