# WebArchiver Human-Handoff Extension

Companion Chrome/Edge extension (Manifest V3) for the crawler's fetch-escalation
pipeline. When the crawler cannot clear a Cloudflare/captcha/login challenge
automatically, it parks the URL; this extension auto-opens it for a human to
solve and returns the resulting cookies so the crawl resumes.

## How it works

1. The crawler parks unsolved challenges (`PendingHumanChallenge`) and exposes
   them at `/api/handoff/*` (bearer-token auth).
2. The extension's service worker polls `GET /api/handoff/next` every ~30s. On a
   claim it opens the challenge URL in a new tab.
3. `content.js` shows a banner with a **"Solved — resume crawl"** button and
   auto-detects common captcha success tokens (Turnstile / reCAPTCHA / hCaptcha).
4. On solve, the worker reads the tab's cookies (`chrome.cookies`) and POSTs them
   to `POST /api/handoff/{id}/cookies`. The crawler merges them into the per-apex
   session and flips the URL's frontier state back to `retry` — the crawl resumes
   with the authenticated/cleared session.

## Install (developer mode)

1. Run the crawler with a token set: `WEBARCHIVER_HUMAN_HANDOFF_TOKEN=…`.
2. `chrome://extensions` → enable **Developer mode** → **Load unpacked** → select
   this `extension/` directory.
3. Open the extension's **Options** (or popup) and set the **API base URL** and
   the **handoff token**. Use **Check now** in the popup to claim immediately.

## Permissions

`cookies` + `<all_urls>` (read the solved session cookies), `tabs` (open the
challenge), `alarms` (poll), `storage` (config + the tab→challenge map). The token
is stored in `chrome.storage.local`; cookies are sent only to the configured API.
