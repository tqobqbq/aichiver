# Browser Extension Design

## Goals

The browser extension supports two primary flows:
- single-page capture
- time-window capture

It also acts as the preferred import path for authenticated session materials.

## Browser target

v1 targets Chromium-based browsers first:
- Chrome
- Edge
- other Chromium-compatible browsers where practical

## Single-page capture

The extension should collect:
- URL
- title
- page HTML/DOM capture
- visible links if available
- optional screenshot metadata
- workspace and user context

This payload is sent to the backend and then handled by the routed crawler script.

## Time-window capture

The extension should record:
- navigation events
- active tab URL changes
- periodic DOM captures for active pages
- timestamps and session identifiers

The backend stores this in browser session tables and can promote important pages into normal script-driven captures.

## Offline support

v1 requires local buffering when the browser is temporarily offline.

Expected behavior:
- queue unsent events locally
- replay them in order on reconnect
- mark upload state to avoid duplicates

## Auth model

The extension authenticates with a plugin token tied to:
- user
- workspace
- plugin client instance

## Session import

For authenticated crawling, the extension is the preferred import path for session materials.

Requirements:
- capture the minimal necessary browser state
- let the user explicitly control allowed domains/subdomains
- upload encrypted session material to the backend
- support revocation and expiry

## Security boundaries

- no cross-workspace session reuse
- no session reuse outside user-approved allowlists
- all imports and reuses are audited
- sensitive data is treated separately from ordinary crawl state
