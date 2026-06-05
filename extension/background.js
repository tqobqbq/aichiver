// WebArchiver human-handoff companion — service worker.
//
// Polls the crawler for parked challenges, opens each in a real tab, and once a
// person solves it (content.js banner button, or auto-detected captcha token)
// captures the page's cookies and posts them back so the crawl resumes.

const POLL_ALARM = "wa-handoff-poll";

chrome.runtime.onInstalled.addListener(schedulePoll);
chrome.runtime.onStartup.addListener(schedulePoll);
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === POLL_ALARM) pollOnce();
});

function schedulePoll() {
  chrome.alarms.create(POLL_ALARM, { periodInMinutes: 0.5 });
}

async function getConfig() {
  const { apiBase, token } = await chrome.storage.local.get(["apiBase", "token"]);
  return { apiBase: (apiBase || "").replace(/\/+$/, ""), token: token || "" };
}

async function trackedTabs() {
  return (await chrome.storage.session.get("tabs")).tabs || {};
}

async function pollOnce() {
  const { apiBase, token } = await getConfig();
  if (!apiBase || !token) return { ok: false, reason: "not_configured" };
  let response;
  try {
    response = await fetch(`${apiBase}/api/handoff/next`, { headers: { Authorization: `Bearer ${token}` } });
  } catch (error) {
    return { ok: false, reason: String(error) };
  }
  if (response.status === 204) return { ok: true, claimed: false };
  if (response.status !== 200) return { ok: false, reason: `http_${response.status}` };
  const challenge = await response.json();
  const tab = await chrome.tabs.create({ url: challenge.url, active: true });
  const tabs = await trackedTabs();
  tabs[tab.id] = challenge;
  await chrome.storage.session.set({ tabs });
  return { ok: true, claimed: true, challenge };
}

async function submitSolved(tabId, challenge) {
  const { apiBase, token } = await getConfig();
  if (!apiBase || !token) return;
  const target = challenge.final_url || challenge.url;
  const cookies = await chrome.cookies.getAll({ url: target });
  const body = JSON.stringify({
    claim_token: challenge.claim_token,
    final_url: target,
    user_agent: navigator.userAgent,
    cookies: cookies.map((c) => ({
      name: c.name,
      value: c.value,
      domain: c.domain,
      path: c.path,
      secure: c.secure,
      httpOnly: c.httpOnly,
      expires: c.expirationDate,
      sameSite: c.sameSite,
    })),
  });
  try {
    await fetch(`${apiBase}/api/handoff/${challenge.challenge_id}/cookies`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body,
    });
  } catch (error) {
    // Leave the tab open so the operator can retry; the claim will expire and re-queue.
    return;
  }
  const tabs = await trackedTabs();
  delete tabs[tabId];
  await chrome.storage.session.set({ tabs });
  try {
    await chrome.tabs.remove(tabId);
  } catch (error) {
    /* tab already closed */
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    const tabId = sender.tab && sender.tab.id;
    if (message.type === "poll-now") {
      sendResponse(await pollOnce());
      return;
    }
    const tabs = await trackedTabs();
    if (message.type === "whoami") {
      sendResponse({ challenge: tabs[tabId] || null });
      return;
    }
    if (message.type === "solved" && tabs[tabId]) {
      await submitSolved(tabId, tabs[tabId]);
    }
    sendResponse({ ok: true });
  })();
  return true; // keep the message channel open for the async response
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const tabs = await trackedTabs();
  if (tabs[tabId]) {
    delete tabs[tabId];
    await chrome.storage.session.set({ tabs });
  }
});
