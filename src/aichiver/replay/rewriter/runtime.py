"""Replay URL mapping and browser runtime injection sources."""

from __future__ import annotations

import json
from urllib.parse import urljoin, urlsplit

from aichiver.url_identity import replay_url


def archived_url(
    value: str | None,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    if not value:
        return value or ""
    stripped = value.strip()
    lowered = stripped.casefold()
    if lowered.startswith(("#", "data:", "mailto:", "tel:", "javascript:", "blob:")):
        return value
    absolute = urljoin(base_url, stripped)
    parts = urlsplit(absolute)
    if parts.scheme.casefold() not in {"http", "https"}:
        return value
    if absolute.startswith(f"{replay_origin.rstrip('/')}/render/"):
        return absolute
    try:
        return replay_url(replay_origin, parent_timestamp, absolute)
    except ValueError:
        return value

def replay_runtime_script(*, base_url: str, parent_timestamp: int, replay_origin: str) -> str:
    config = json.dumps(
        {
            "originalBase": base_url,
            "parentTimestamp": parent_timestamp,
            "replayOrigin": replay_origin.rstrip("/"),
        },
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    return r"""<script data-aichiver-replay-runtime>
(() => {
  'use strict';
  const config = __AICHIVER_CONFIG__;
  const skip = /^(#|data:|mailto:|tel:|javascript:|blob:)/i;
  const replayRoutePrefix = `${config.replayOrigin}/render/`;
  const replayPrefix = `${replayRoutePrefix}${config.parentTimestamp}/`;
  const toReplayUrl = (input) => {
    const value = String(input ?? '');
    if (!value || skip.test(value) || value.startsWith(replayRoutePrefix)) return value;
    let absolute;
    try { absolute = new URL(value, config.originalBase).href; } catch (_error) { throw new TypeError('Archived URL is invalid'); }
    if (!/^https?:/i.test(absolute)) return value;
    const parsed = new URL(absolute);
    const hash = parsed.hash;
    parsed.hash = '';
    return replayPrefix + parsed.href + hash;
  };
  const blocked = (name) => function() { throw new DOMException(`${name} is unavailable in archived replay`, 'NotSupportedError'); };
  const assertMethod = (method) => {
    const normalized = String(method || 'GET').toUpperCase();
    if (normalized !== 'GET' && normalized !== 'POST') throw new DOMException('Only GET and POST are replayable', 'NotSupportedError');
    return normalized;
  };

  const NativeRequest = window.Request;
  const mappedRequest = (input, init) => {
    const source = input instanceof NativeRequest
      ? new NativeRequest(input, init)
      : new NativeRequest(toReplayUrl(input), init);
    assertMethod(source.method);
    const mapped = toReplayUrl(source.url);
    if (mapped === source.url) return source;
    const options = {
      method: source.method, headers: source.headers, mode: source.mode,
      credentials: source.credentials, cache: source.cache, redirect: source.redirect,
      referrerPolicy: source.referrerPolicy, keepalive: source.keepalive, signal: source.signal
    };
    if (source.method !== 'GET' && source.method !== 'HEAD') options.body = source.body;
    if ('duplex' in source) options.duplex = source.duplex;
    return new NativeRequest(mapped, options);
  };
  window.Request = function(input, init) {
    return mappedRequest(input, init);
  };
  window.Request.prototype = NativeRequest.prototype;
  const nativeFetch = window.fetch;
  window.fetch = function(input, init) {
    return nativeFetch.call(this, mappedRequest(input, init));
  };
  const nativeOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    assertMethod(method);
    return nativeOpen.call(this, method, toReplayUrl(url), ...rest);
  };
  if (typeof navigator.sendBeacon === 'function') {
    const nativeBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = (url, data) => nativeBeacon(toReplayUrl(url), data);
  }

  const mapSrcset = (input) => {
    const value = String(input ?? '');
    if (/(^|,)\s*data:/i.test(value)) return value;
    return value.split(',').map((candidate) => {
      const match = candidate.trim().match(/^(\S+)([\s\S]*)$/);
      return match ? toReplayUrl(match[1]) + match[2] : candidate;
    }).join(', ');
  };
  const mapCss = (input) => String(input ?? '')
    .replace(/url\(\s*(['"]?)(.*?)\1\s*\)/gi, (_all, quote, url) => `url(${quote || "'"}${toReplayUrl(url)}${quote || "'"})`)
    .replace(/(@import\s+)(['"])(.*?)\2/gi, (_all, prefix, quote, url) => `${prefix}${quote}${toReplayUrl(url)}${quote}`);

  const urlProperties = [
    [window.HTMLAnchorElement, 'href', toReplayUrl], [window.HTMLAreaElement, 'href', toReplayUrl],
    [window.HTMLBaseElement, 'href', toReplayUrl], [window.HTMLImageElement, 'src', toReplayUrl],
    [window.HTMLImageElement, 'srcset', mapSrcset], [window.HTMLScriptElement, 'src', toReplayUrl],
    [window.HTMLLinkElement, 'href', toReplayUrl], [window.HTMLFormElement, 'action', toReplayUrl],
    [window.HTMLInputElement, 'formAction', toReplayUrl], [window.HTMLInputElement, 'src', toReplayUrl],
    [window.HTMLButtonElement, 'formAction', toReplayUrl], [window.HTMLMediaElement, 'src', toReplayUrl],
    [window.HTMLVideoElement, 'poster', toReplayUrl], [window.HTMLSourceElement, 'src', toReplayUrl],
    [window.HTMLSourceElement, 'srcset', mapSrcset], [window.HTMLTrackElement, 'src', toReplayUrl],
    [window.HTMLIFrameElement, 'src', toReplayUrl], [window.HTMLObjectElement, 'data', toReplayUrl]
  ];
  for (const [owner, property, mapper] of urlProperties) {
    const descriptor = owner && Object.getOwnPropertyDescriptor(owner.prototype, property);
    if (!descriptor || !descriptor.set || !descriptor.get) continue;
    Object.defineProperty(owner.prototype, property, {
      configurable: descriptor.configurable,
      enumerable: descriptor.enumerable,
      get: descriptor.get,
      set(value) { return descriptor.set.call(this, mapper(value)); }
    });
  }
  const nativeSetAttribute = Element.prototype.setAttribute;
  const urlAttrs = new Set(['href', 'src', 'action', 'formaction', 'poster', 'data', 'xlink:href']);
  Element.prototype.setAttribute = function(name, value) {
    const normalized = String(name).toLowerCase();
    const mapped = urlAttrs.has(normalized) ? toReplayUrl(value) : normalized === 'srcset' ? mapSrcset(value) : normalized === 'style' ? mapCss(value) : value;
    return nativeSetAttribute.call(this, name, mapped);
  };
  const nativeSetAttributeNS = Element.prototype.setAttributeNS;
  Element.prototype.setAttributeNS = function(namespace, name, value) {
    const localName = String(name).split(':').pop().toLowerCase();
    return nativeSetAttributeNS.call(this, namespace, name, localName === 'href' ? toReplayUrl(value) : value);
  };
  const selector = '[href],[src],[srcset],[action],[formaction],[poster],[data],[style]';
  const rewriteElement = (node) => {
    if (!node || node.nodeType !== Node.ELEMENT_NODE) return;
    for (const name of urlAttrs) if (node.hasAttribute(name)) node.setAttribute(name, node.getAttribute(name));
    for (const name of ['srcset', 'style']) if (node.hasAttribute(name)) node.setAttribute(name, node.getAttribute(name));
  };
  const rewriteTree = (node) => {
    rewriteElement(node);
    if (node && node.querySelectorAll) node.querySelectorAll(selector).forEach(rewriteElement);
  };
  new MutationObserver((records) => {
    for (const record of records) for (const node of record.addedNodes) rewriteTree(node);
  }).observe(document.documentElement, {childList: true, subtree: true});

  if (window.CSSStyleDeclaration) {
    const nativeSetProperty = CSSStyleDeclaration.prototype.setProperty;
    CSSStyleDeclaration.prototype.setProperty = function(name, value, priority) { return nativeSetProperty.call(this, name, mapCss(value), priority); };
    const cssText = Object.getOwnPropertyDescriptor(CSSStyleDeclaration.prototype, 'cssText');
    if (cssText && cssText.set && cssText.get) Object.defineProperty(CSSStyleDeclaration.prototype, 'cssText', {...cssText, set(value) { return cssText.set.call(this, mapCss(value)); }});
  }
  if (window.CSSStyleSheet && CSSStyleSheet.prototype.insertRule) {
    const nativeInsertRule = CSSStyleSheet.prototype.insertRule;
    CSSStyleSheet.prototype.insertRule = function(rule, index) { return nativeInsertRule.call(this, mapCss(rule), index); };
  }

  const nativeOpenWindow = window.open;
  window.open = (url, ...rest) => {
    try {
      return nativeOpenWindow.call(window, toReplayUrl(url), ...rest);
    } catch (error) {
      if (
        error instanceof DOMException
        && (error.name === 'NotSupportedError' || error.name === 'InvalidAccessError')
      ) return null;
      throw error;
    }
  };
  document.addEventListener('click', (event) => {
    const anchor = event.target && event.target.closest && event.target.closest('a[href],area[href]');
    if (anchor) anchor.setAttribute('href', anchor.getAttribute('href'));
  }, true);
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (form instanceof HTMLFormElement) form.action = form.getAttribute('action') || config.originalBase;
  }, true);
  for (const method of ['assign', 'replace']) {
    try {
      const native = window.location[method].bind(window.location);
      window.location[method] = (url) => native(toReplayUrl(url));
    } catch (_error) {}
  }
  for (const method of ['pushState', 'replaceState']) {
    const native = history[method];
    history[method] = function(state, unused, url) { return native.call(this, state, unused, url == null ? url : toReplayUrl(url)); };
  }

  if (window.Audio) {
    const NativeAudio = window.Audio;
    window.Audio = function(url) { const audio = new NativeAudio(); if (url != null) audio.src = toReplayUrl(url); return audio; };
    window.Audio.prototype = NativeAudio.prototype;
  }

  const wrapWorker = (NativeWorker) => NativeWorker && function(url, options) { return new NativeWorker(toReplayUrl(url), options); };
  if (window.Worker) { const NativeWorker = window.Worker; window.Worker = wrapWorker(NativeWorker); window.Worker.prototype = NativeWorker.prototype; }
  if (window.SharedWorker) { const NativeSharedWorker = window.SharedWorker; window.SharedWorker = wrapWorker(NativeSharedWorker); window.SharedWorker.prototype = NativeSharedWorker.prototype; }
  if (navigator.serviceWorker) navigator.serviceWorker.register = blocked('ServiceWorker');
  if (window.WebSocket) window.WebSocket = blocked('WebSocket');
  if (window.EventSource) window.EventSource = blocked('EventSource');
  if (window.WebTransport) window.WebTransport = blocked('WebTransport');
  for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection']) {
    if (window[name]) window[name] = blocked(name);
  }
})();
</script>""".replace("__AICHIVER_CONFIG__", config)

def replay_worker_runtime_script(*, base_url: str, parent_timestamp: int, replay_origin: str) -> str:
    config = json.dumps(
        {"originalBase": base_url, "parentTimestamp": parent_timestamp, "replayOrigin": replay_origin.rstrip("/")},
        separators=(",", ":"),
    )
    return """(() => {
  'use strict';
  const config = __AICHIVER_CONFIG__;
  const skip = /^(#|data:|mailto:|tel:|javascript:|blob:)/i;
  const replayRoutePrefix = `${config.replayOrigin}/render/`;
  const replayPrefix = `${replayRoutePrefix}${config.parentTimestamp}/`;
  const map = (input) => {
    const value = String(input ?? '');
    if (!value || skip.test(value) || value.startsWith(replayRoutePrefix)) return value;
    const url = new URL(value, config.originalBase);
    if (!/^https?:$/i.test(url.protocol)) return value;
    const hash = url.hash; url.hash = '';
    return replayPrefix + url.href + hash;
  };
  const blocked = (name) => function() { throw new DOMException(`${name} is unavailable in archived replay`, 'NotSupportedError'); };
  const assertMethod = (method) => {
    const normalized = String(method || 'GET').toUpperCase();
    if (normalized !== 'GET' && normalized !== 'POST') throw new DOMException('Only GET and POST are replayable', 'NotSupportedError');
  };
  const NativeRequest = self.Request;
  const mappedRequest = (input, init) => {
    const source = input instanceof NativeRequest
      ? new NativeRequest(input, init)
      : new NativeRequest(map(input), init);
    assertMethod(source.method);
    const mapped = map(source.url); if (mapped === source.url) return source;
    const options = {method: source.method, headers: source.headers, mode: source.mode, credentials: source.credentials,
      cache: source.cache, redirect: source.redirect, referrerPolicy: source.referrerPolicy, keepalive: source.keepalive, signal: source.signal};
    if (source.method !== 'GET' && source.method !== 'HEAD') options.body = source.body;
    if ('duplex' in source) options.duplex = source.duplex;
    return new NativeRequest(mapped, options);
  };
  self.Request = function(input, init) { return mappedRequest(input, init); };
  self.Request.prototype = NativeRequest.prototype;
  const nativeFetch = self.fetch; self.fetch = (input, init) => nativeFetch(mappedRequest(input, init));
  const nativeImportScripts = self.importScripts; if (nativeImportScripts) self.importScripts = (...urls) => nativeImportScripts(...urls.map(map));
  if (self.XMLHttpRequest) {
    const nativeOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) { assertMethod(method); return nativeOpen.call(this, method, map(url), ...rest); };
  }
  if (self.Worker) { const NativeWorker = self.Worker; self.Worker = function(url, options) { return new NativeWorker(map(url), options); }; self.Worker.prototype = NativeWorker.prototype; }
  for (const name of ['WebSocket', 'EventSource', 'WebTransport', 'RTCPeerConnection', 'webkitRTCPeerConnection']) {
    if (self[name]) self[name] = blocked(name);
  }
})();\n""".replace("__AICHIVER_CONFIG__", config)
