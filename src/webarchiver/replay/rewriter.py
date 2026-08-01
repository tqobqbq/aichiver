from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from webarchiver.url_identity import replay_url


_URL_ATTRIBUTES = {
    "action",
    "data",
    "formaction",
    "href",
    "poster",
    "src",
    "xlink:href",
}
_NETWORK_HINTS = {"dns-prefetch", "preconnect", "prefetch", "prerender"}
_META_REFRESH = re.compile(r"^(?P<prefix>\s*\d+\s*;\s*url\s*=\s*)(?P<url>.*)$", re.IGNORECASE)


def rewrite_replay_html(
    html: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    tree = HTMLParser(html)
    effective_base = _document_base(tree, base_url)
    for node in list(tree.css("*")):
        tag = (node.tag or "").casefold()
        attributes = node.attributes
        if tag == "meta" and str(attributes.get("http-equiv", "")).casefold() == "content-security-policy":
            node.decompose()
            continue
        if tag == "link":
            relations = {item.casefold() for item in str(attributes.get("rel", "")).split()}
            if relations & _NETWORK_HINTS and "stylesheet" not in relations:
                node.decompose()
                continue
        if "ping" in attributes:
            del node.attrs["ping"]
        rewritten_any = False
        for name in _URL_ATTRIBUTES:
            value = attributes.get(name)
            if value is None:
                continue
            rewritten = archived_url(
                value,
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
            if rewritten != value:
                node.attrs[name] = rewritten
                rewritten_any = True
        if "srcset" in attributes:
            rewritten_srcset = rewrite_srcset(
                attributes.get("srcset"),
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
            if rewritten_srcset != attributes.get("srcset"):
                node.attrs["srcset"] = rewritten_srcset
                rewritten_any = True
        if "style" in attributes:
            node.attrs["style"] = rewrite_replay_css(
                attributes.get("style") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if tag == "style" and node.child is not None:
            node.child.replace_with(
                rewrite_replay_css(
                    node.text(),
                    base_url=effective_base,
                    parent_timestamp=parent_timestamp,
                    replay_origin=replay_origin,
                )
            )
        if (
            tag == "script"
            and node.child is not None
            and str(attributes.get("type", "")).strip().casefold() == "module"
            and "src" not in attributes
        ):
            node.child.replace_with(
                rewrite_replay_javascript(
                    node.text(),
                    base_url=effective_base,
                    parent_timestamp=parent_timestamp,
                    replay_origin=replay_origin,
                )
            )
        if "srcdoc" in attributes:
            node.attrs["srcdoc"] = rewrite_replay_html(
                attributes.get("srcdoc") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if tag == "meta" and str(attributes.get("http-equiv", "")).casefold() == "refresh":
            node.attrs["content"] = _rewrite_meta_refresh(
                attributes.get("content") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if rewritten_any:
            if "integrity" in node.attributes:
                del node.attrs["integrity"]
    serialized = tree.html
    if tree.css_first("script[data-webarchiver-replay-runtime]") is not None:
        return serialized
    return _inject_runtime(
        serialized,
        replay_runtime_script(
            base_url=effective_base,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        ),
    )


def rewrite_replay_css(
    css: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    return _rewrite_css_tokens(
        css,
        lambda value: archived_url(
            value,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        ),
    )


def rewrite_replay_javascript(
    source: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    """Rewrite statically identifiable ESM specifiers without changing code shape.

    The lexer deliberately skips constructs it cannot prove are string-literal
    module specifiers. CSP and replay-origin routing then make those cases fail
    locally instead of reaching the live origin.
    """

    tokens = _javascript_tokens(source)
    replacements: dict[tuple[int, int], str] = {}
    for index, token in enumerate(tokens):
        if token.kind != "identifier" or token.value not in {"import", "export"}:
            continue
        if index and tokens[index - 1].value == ".":
            continue
        string_token = _module_specifier_token(tokens, index)
        if string_token is None:
            continue
        specifier = _javascript_string_value(string_token.value)
        if specifier is None or not _is_url_like_module_specifier(specifier):
            continue
        mapped = archived_url(
            specifier,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        )
        if mapped != specifier:
            replacements[(string_token.start, string_token.end)] = _javascript_string(mapped, string_token.value[0])
    if not replacements:
        return source
    output = source
    for (start, end), replacement in sorted(replacements.items(), reverse=True):
        output = output[:start] + replacement + output[end:]
    return output


def rewrite_srcset(
    value: str | None,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str | None:
    if not value:
        return value
    candidates = _srcset_candidates(value)
    rewritten: list[str] = []
    for candidate in candidates:
        stripped = candidate.strip()
        if not stripped:
            continue
        url_value, separator, descriptor = stripped.partition(" ")
        mapped = archived_url(
            url_value,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        )
        rewritten.append(f"{mapped}{separator}{descriptor}" if separator else mapped)
    return ", ".join(rewritten)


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
    return r"""<script data-webarchiver-replay-runtime>
(() => {
  'use strict';
  const config = __WEBARCHIVER_CONFIG__;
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
</script>""".replace("__WEBARCHIVER_CONFIG__", config)


def replay_worker_runtime_script(*, base_url: str, parent_timestamp: int, replay_origin: str) -> str:
    config = json.dumps(
        {"originalBase": base_url, "parentTimestamp": parent_timestamp, "replayOrigin": replay_origin.rstrip("/")},
        separators=(",", ":"),
    )
    return """(() => {
  'use strict';
  const config = __WEBARCHIVER_CONFIG__;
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
})();\n""".replace("__WEBARCHIVER_CONFIG__", config)


@dataclass(frozen=True, slots=True)
class _JavaScriptToken:
    kind: str
    value: str
    start: int
    end: int


def _javascript_tokens(source: str) -> list[_JavaScriptToken]:
    tokens: list[_JavaScriptToken] = []
    index = 0
    while index < len(source):
        character = source[index]
        if character.isspace():
            index += 1
            continue
        if source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline < 0 else newline + 1
            continue
        if source.startswith("/*", index):
            closing = source.find("*/", index + 2)
            index = len(source) if closing < 0 else closing + 2
            continue
        if character in {"'", '"'}:
            end = _scan_javascript_quoted(source, index, character)
            tokens.append(_JavaScriptToken("string", source[index:end], index, end))
            index = end
            continue
        if character == "`":
            index = _scan_javascript_quoted(source, index, character)
            continue
        if _javascript_identifier_start(character):
            end = index + 1
            while end < len(source) and _javascript_identifier_part(source[end]):
                end += 1
            tokens.append(_JavaScriptToken("identifier", source[index:end], index, end))
            index = end
            continue
        if character.isdigit():
            end = index + 1
            while end < len(source) and (source[end].isalnum() or source[end] in {".", "_"}):
                end += 1
            tokens.append(_JavaScriptToken("number", source[index:end], index, end))
            index = end
            continue
        if character == "/" and _javascript_regex_can_start(tokens[-1] if tokens else None):
            end = _scan_javascript_regex(source, index)
            tokens.append(_JavaScriptToken("regex", source[index:end], index, end))
            index = end
            continue
        tokens.append(_JavaScriptToken("punctuation", character, index, index + 1))
        index += 1
    return tokens


def _module_specifier_token(tokens: list[_JavaScriptToken], index: int) -> _JavaScriptToken | None:
    token = tokens[index]
    following = index + 1
    if following >= len(tokens):
        return None
    if token.value == "import":
        if tokens[following].value == "(":
            following += 1
            return tokens[following] if following < len(tokens) and tokens[following].kind == "string" else None
        if tokens[following].kind == "string":
            return tokens[following]
        if tokens[following].value == ".":
            return None
    for cursor in range(following, len(tokens) - 1):
        current = tokens[cursor]
        if current.value == ";":
            break
        if current.kind == "identifier" and current.value == "from" and tokens[cursor + 1].kind == "string":
            return tokens[cursor + 1]
    return None


def _javascript_string_value(token: str) -> str | None:
    if len(token) < 2 or token[-1] != token[0] or token[0] not in {"'", '"'}:
        return None
    value = token[1:-1]
    if "\\" not in value:
        return value
    unescaped = value.replace("\\/", "/")
    return unescaped if "\\" not in unescaped else None


def _javascript_string(value: str, quote_character: str) -> str:
    escaped = value.replace("\\", "\\\\").replace(quote_character, f"\\{quote_character}")
    return f"{quote_character}{escaped}{quote_character}"


def _is_url_like_module_specifier(value: str) -> bool:
    lowered = value.casefold()
    return value.startswith(("/", "./", "../", "?", "#")) or lowered.startswith(("http://", "https://"))


def _scan_javascript_quoted(source: str, start: int, quote_character: str) -> int:
    index = start + 1
    while index < len(source):
        if source[index] == "\\":
            index += 2
            continue
        if source[index] == quote_character:
            return index + 1
        index += 1
    return len(source)


def _scan_javascript_regex(source: str, start: int) -> int:
    index = start + 1
    character_class = False
    while index < len(source):
        character = source[index]
        if character == "\\":
            index += 2
            continue
        if character == "[":
            character_class = True
        elif character == "]":
            character_class = False
        elif character == "/" and not character_class:
            index += 1
            while index < len(source) and _javascript_identifier_part(source[index]):
                index += 1
            return index
        elif character in {"\n", "\r"}:
            return start + 1
        index += 1
    return len(source)


def _javascript_regex_can_start(previous: _JavaScriptToken | None) -> bool:
    if previous is None:
        return True
    if previous.kind == "identifier":
        return previous.value in {
            "await", "case", "delete", "in", "instanceof", "new", "of", "return", "throw", "typeof", "void", "yield"
        }
    if previous.kind in {"number", "regex", "string"} or previous.value in {")", "]", "}"}:
        return False
    return previous.value != "."


def _javascript_identifier_start(character: str) -> bool:
    return character in {"$", "_"} or character.isalpha() or ord(character) >= 128


def _javascript_identifier_part(character: str) -> bool:
    return _javascript_identifier_start(character) or character.isdigit()


def _document_base(tree: HTMLParser, fallback: str) -> str:
    for node in tree.css("base[href]"):
        value = node.attributes.get("href")
        if value:
            candidate = urljoin(fallback, value)
            if urlsplit(candidate).scheme.casefold() in {"http", "https"}:
                return candidate
    return fallback


def _rewrite_meta_refresh(
    content: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    match = _META_REFRESH.match(content)
    if match is None:
        return content
    raw_url = match.group("url").strip().strip("'\"")
    return match.group("prefix") + archived_url(
        raw_url,
        base_url=base_url,
        parent_timestamp=parent_timestamp,
        replay_origin=replay_origin,
    )


def _srcset_candidates(value: str) -> list[str]:
    candidates: list[str] = []
    start = 0
    quote_char: str | None = None
    parentheses = 0
    for index, character in enumerate(value):
        if quote_char:
            if character == quote_char and (index == 0 or value[index - 1] != "\\"):
                quote_char = None
        elif character in {"'", '"'}:
            quote_char = character
        elif character == "(":
            parentheses += 1
        elif character == ")" and parentheses:
            parentheses -= 1
        elif character == "," and not parentheses:
            current = value[start:index]
            if current.lstrip().casefold().startswith("data:") and not any(char.isspace() for char in current.strip()):
                continue
            candidates.append(current)
            start = index + 1
    candidates.append(value[start:])
    return candidates


def _rewrite_css_tokens(css: str, mapper) -> str:
    output: list[str] = []
    index = 0
    import_pending = False
    while index < len(css):
        if css.startswith("/*", index):
            end = css.find("*/", index + 2)
            end = len(css) if end < 0 else end + 2
            output.append(css[index:end])
            index = end
            continue
        character = css[index]
        if character in {"'", '"'}:
            token, index = _css_string(css, index)
            if import_pending:
                quote_char = token[0]
                mapped = mapper(_css_unescape(token[1:-1]))
                output.append(f"{quote_char}{mapped}{quote_char}")
                import_pending = False
            else:
                output.append(token)
            continue
        if css[index : index + 7].casefold() == "@import" and _identifier_boundary(css, index + 7):
            output.append(css[index : index + 7])
            index += 7
            import_pending = True
            continue
        if css[index : index + 3].casefold() == "url" and _identifier_boundary(css, index + 3):
            cursor = index + 3
            while cursor < len(css) and css[cursor].isspace():
                cursor += 1
            if cursor < len(css) and css[cursor] == "(":
                token, cursor = _css_url(css, index, cursor)
                raw = token[token.find("(") + 1 : -1].strip()
                quote_char = raw[0] if raw[:1] in {"'", '"'} and raw[-1:] == raw[:1] else "'"
                if raw[:1] in {"'", '"'} and raw[-1:] == raw[:1]:
                    raw = raw[1:-1]
                output.append(f"url({quote_char}{mapper(_css_unescape(raw))}{quote_char})")
                index = cursor
                import_pending = False
                continue
        output.append(character)
        if character == ";":
            import_pending = False
        index += 1
    return "".join(output)


def _css_string(css: str, start: int) -> tuple[str, int]:
    quote_char = css[start]
    index = start + 1
    while index < len(css):
        if css[index] == "\\":
            index += 2
            continue
        if css[index] == quote_char:
            return css[start : index + 1], index + 1
        index += 1
    return css[start:], len(css)


def _css_url(css: str, start: int, opening: int) -> tuple[str, int]:
    index = opening + 1
    quote_char: str | None = None
    while index < len(css):
        character = css[index]
        if character == "\\":
            index += 2
            continue
        if quote_char:
            if character == quote_char:
                quote_char = None
        elif character in {"'", '"'}:
            quote_char = character
        elif character == ")":
            return css[start : index + 1], index + 1
        index += 1
    return css[start:], len(css)


def _identifier_boundary(css: str, index: int) -> bool:
    return index >= len(css) or not (css[index].isalnum() or css[index] in {"_", "-"})


def _css_unescape(value: str) -> str:
    return value.replace("\\\n", "").replace("\\\r\n", "")


def _inject_runtime(html: str, runtime: str) -> str:
    head_open = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if head_open:
        return html[: head_open.end()] + runtime + html[head_open.end() :]
    html_open = re.search(r"<html\b[^>]*>", html, flags=re.IGNORECASE)
    if html_open:
        return html[: html_open.end()] + "<head>" + runtime + "</head>" + html[html_open.end() :]
    return runtime + html


__all__ = [
    "archived_url",
    "replay_runtime_script",
    "replay_worker_runtime_script",
    "rewrite_replay_css",
    "rewrite_replay_html",
    "rewrite_replay_javascript",
    "rewrite_srcset",
]
