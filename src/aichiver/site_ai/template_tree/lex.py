"""Byte-faithful HTML tokenizer for the template-wrapper engine.

A flat token stream over the *raw* bytes — no DOM, no tag dropping, no
normalisation. ``"".join(t.raw for t in tokenize(html)) == html`` always holds,
so any FIXED (cross-page-constant) run reproduced from these tokens is the
original HTML verbatim. Diffing this stream is how §3 finds same vs changed.

Raw-text elements (``script``/``style``/``textarea``/``title``/``pre``) keep their body
as one opaque ``rawtext`` token — their content is not HTML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_VOID = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)
_RAWTEXT = frozenset(("script", "style", "textarea", "title", "pre"))
_CLASS_TOKEN = re.compile(r"[A-Za-z][\w-]*\Z")


@dataclass(slots=True)
class Tok:
    """One lexical unit. ``raw`` is verbatim; ``key`` drives diff alignment."""

    kind: str                                   # open|close|void|text|comment|doctype|rawtext
    raw: str
    name: str = ""                              # tag name (lowercased) for tags
    attrs: tuple[tuple[str, str, str], ...] = ()  # (name, value, quote) for open/void
    classes: tuple[str, ...] = field(default=())  # structural class tokens (alignment identity)

    @property
    def key(self) -> tuple:
        if self.kind in ("text", "rawtext", "comment", "doctype"):
            return (self.kind,)
        if self.kind == "close":
            return ("close", self.name)
        return (self.kind, self.name, self.classes)

    @property
    def attr_map(self) -> dict[str, str]:
        return {n: v for n, v, _ in self.attrs}


def structural_classes(class_value: str) -> tuple[str, ...]:
    """Lowercase css-name class tokens anchor alignment; hashy/long tokens drop."""
    out: list[str] = []
    for tok in class_value.split():
        if len(tok) > 24 or not _CLASS_TOKEN.match(tok):
            continue
        if any(c.isdigit() for c in tok) and "-" not in tok and "_" not in tok:
            continue  # e.g. an "abc123" hash
        if tok.islower():
            out.append(tok)
    return tuple(sorted(out))


def tokenize(html: str) -> list[Tok]:
    toks: list[Tok] = []
    i, n = 0, len(html)
    while i < n:
        if html[i] != "<":
            j = html.find("<", i)
            j = n if j == -1 else j
            toks.append(Tok("text", html[i:j]))
            i = j
            continue
        if html.startswith("<!--", i):
            j = html.find("-->", i + 4)
            j = n if j == -1 else j + 3
            toks.append(Tok("comment", html[i:j]))
            i = j
            continue
        if html.startswith("<!", i) or html.startswith("<?", i):
            j = html.find(">", i)
            j = n if j == -1 else j + 1
            toks.append(Tok("doctype", html[i:j]))
            i = j
            continue
        end = _tag_end(html, i)
        raw = html[i:end]
        if html.startswith("</", i):
            toks.append(Tok("close", raw, name=_close_name(raw)))
            i = end
            continue
        name, attrs = _parse_open(raw)
        self_closing = raw.rstrip().endswith("/>")
        kind = "void" if (name in _VOID or self_closing) else "open"
        classes = structural_classes(next((v for n, v, _ in attrs if n == "class"), ""))
        toks.append(Tok(kind, raw, name=name, attrs=attrs, classes=classes))
        i = end
        if kind == "open" and name in _RAWTEXT:
            close = re.compile(r"</" + re.escape(name) + r"\b", re.I).search(html, i)
            body_end = close.start() if close else n
            if body_end > i:
                toks.append(Tok("rawtext", html[i:body_end], name=name))
            i = body_end
    return toks


def _tag_end(html: str, start: int) -> int:
    """Index just past the closing ``>`` of the tag at ``start`` (quote-aware)."""
    i, n, quote = start + 1, len(html), ""
    while i < n:
        c = html[i]
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == ">":
            return i + 1
        i += 1
    return n


def _close_name(raw: str) -> str:
    return raw[2:].strip(" \t\r\n/>").split()[0].lower() if raw[2:].strip(" \t\r\n/>") else ""


_ATTR = re.compile(r"""([^\s/=>]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'=<>`]+))?""")


def _parse_open(raw: str) -> tuple[str, tuple[tuple[str, str, str], ...]]:
    inner = raw[1:-1] if raw.endswith(">") else raw[1:]
    inner = inner.rstrip("/").strip()
    if not inner:
        return "", ()
    m = re.match(r"[^\s/>]+", inner)
    name = m.group(0).lower()
    attrs: list[tuple[str, str, str]] = []
    for am in _ATTR.finditer(inner[m.end():]):
        key = am.group(1)
        rawval = am.group(2) or ""
        if len(rawval) >= 2 and rawval[0] in "\"'" and rawval[-1] == rawval[0]:
            quote, val = rawval[0], rawval[1:-1]   # remember the quote char for faithful re-serialisation
        else:
            quote, val = "", rawval                # unquoted value or valueless attr (e.g. `disabled`)
        attrs.append((key.lower(), val, quote))
    return name, tuple(attrs)
