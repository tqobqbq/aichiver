"""Deterministic template induction by token diff (no LLM, no hashing).

Tokenise each same-template page (§lex), align the streams by LCS, and read off
the wrapper: cross-page-constant runs become FIXED literals; runs that vary
become holes; repeated units become iterators; present-in-some runs become
optionals. One template per page-type cluster. See §3 of
docs/g3-template-wrapper-render-extraction-design.md.
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlparse

from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.safety import is_volatile

_ITER_MIN = 3          # a unit repeating >= this many times (in any page) is an iterator
_CLUSTER_JACCARD = 0.7
_MIN_SAMPLES = 5       # below this, confidence is scaled down


# --------------------------------------------------------------------------- #
# Iterator pre-pass: collapse repeated sibling units into one ITER token
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class _Iter:
    """A collapsed repeat run: ``units`` are the per-instance token slices."""

    sig: tuple
    units: list[list[Tok]]

    @property
    def key(self) -> tuple:
        return ("iter", self.sig)


def _unit_sig(unit: list[Tok]) -> tuple:
    return tuple(t.key for t in unit)


def _balanced(unit: list[Tok]) -> bool:
    depth = 0
    for t in unit:
        if t.kind == "open":
            depth += 1
        elif t.kind == "close":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and unit and unit[0].kind in ("open", "void")


def _candidate_sigs(pages: list[list[Tok]]) -> set[tuple]:
    """Unit signatures that repeat >= _ITER_MIN times consecutively in any page."""
    sigs: set[tuple] = set()
    for toks in pages:
        n = len(toks)
        i = 0
        while i < n:
            found = False
            for w in range(1, (n - i) // _ITER_MIN + 1):
                unit = toks[i:i + w]
                if not _balanced(unit):
                    continue
                reps = _count_reps(toks, i, w)
                if reps >= _ITER_MIN:
                    sigs.add(_unit_sig(unit))
                    i += w * reps
                    found = True
                    break
            if not found:
                i += 1
    return sigs


def _count_reps(toks: list[Tok], i: int, w: int) -> int:
    sig = [t.key for t in toks[i:i + w]]
    reps, j = 0, i
    while j + w <= len(toks) and [t.key for t in toks[j:j + w]] == sig:
        reps += 1
        j += w
    return reps


def _collapse(toks: list[Tok], sigs: set[tuple]) -> list[Tok | _Iter]:
    """Collapse every run (>=1) of a known iterator unit into one _Iter."""
    if not sigs:
        return list(toks)
    by_len: dict[int, set[tuple]] = {}
    for s in sigs:
        by_len.setdefault(len(s), set()).add(s)
    out: list[Tok | _Iter] = []
    n, i = len(toks), 0
    while i < n:
        hit = None
        for w in sorted(by_len, reverse=True):
            if i + w <= n and _unit_sig(toks[i:i + w]) in by_len[w]:
                hit = w
                break
        if hit is None:
            out.append(toks[i])
            i += 1
            continue
        units: list[list[Tok]] = []
        sig = _unit_sig(toks[i:i + hit])
        while i + hit <= n and _unit_sig(toks[i:i + hit]) == sig:
            units.append(toks[i:i + hit])
            i += hit
        out.append(_Iter(sig=sig, units=units))
    return out


# --------------------------------------------------------------------------- #
# N-way LCS merge
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class _Slot:
    item: Tok | _Iter
    present: int = 1
    raws: list[str] = field(default_factory=list)        # token raws (FIXED vs var)
    attrsets: list[tuple] = field(default_factory=list)  # per-page attrs (tags)
    units: list[list[Tok]] = field(default_factory=list)  # iter: all instances, all pages
    counts: list[int] = field(default_factory=list)       # iter: per-page item count

    @property
    def key(self) -> tuple:
        return self.item.key


def _slot(x: Tok | _Iter) -> _Slot:
    s = _Slot(item=x)
    if isinstance(x, _Iter):
        s.units = list(x.units)
        s.counts = [len(x.units)]
    else:
        s.raws = [x.raw]
        if x.kind in ("open", "void"):
            s.attrsets = [x.attrs]
    return s


def _absorb(s: _Slot, x: Tok | _Iter) -> None:
    s.present += 1
    if isinstance(x, _Iter):
        s.units.extend(x.units)
        s.counts.append(len(x.units))
    else:
        s.raws.append(x.raw)
        if x.kind in ("open", "void"):
            s.attrsets.append(x.attrs)


def _lcs(a: list[tuple], b: list[tuple]) -> list[tuple[int, int]]:
    m, k = len(a), len(b)
    dp = [[0] * (k + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(k - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if a[i] == b[j] else max(dp[i + 1][j], dp[i][j + 1])
    out: list[tuple[int, int]] = []
    i = j = 0
    while i < m and j < k:
        if a[i] == b[j]:
            out.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _merge_page(slots: list[_Slot], page: list[Tok | _Iter]) -> list[_Slot]:
    matches = dict(_lcs([s.key for s in slots], [x.key for x in page]))
    out: list[_Slot] = []
    bi = 0
    for ai, s in enumerate(slots):
        if ai in matches:
            j = matches[ai]
            while bi < j:                       # page-only tokens before the match → new optional slots
                out.append(_slot(page[bi]))
                bi += 1
            _absorb(s, page[bi])
            out.append(s)
            bi += 1
        else:
            out.append(s)                       # template-only token (missing this page)
    while bi < len(page):
        out.append(_slot(page[bi]))
        bi += 1
    return out


# --------------------------------------------------------------------------- #
# Build the Template from merged slots
# --------------------------------------------------------------------------- #
def _build_template(pages: list[list[Tok]], urls: list[str], page_type: str) -> Template:
    sigs = _candidate_sigs(pages)
    seqs = [_collapse(p, sigs) for p in pages]
    slots = [_slot(x) for x in seqs[0]]
    for seq in seqs[1:]:
        slots = _merge_page(slots, seq)
    total = len(pages)
    parts = _to_parts(slots, total, _Namer())
    tmpl = Template(
        parts=parts,
        page_type=page_type,
        sample_count=total,
        url_patterns=tuple(_url_patterns(urls)),
    )
    tmpl.confidence = _confidence(slots, total)
    return tmpl


class _Namer:
    """Deterministic, readable, unique provisional field names (LLM renames later)."""

    def __init__(self) -> None:
        self.used: Counter[str] = Counter()

    def name(self, base: str) -> str:
        base = base or "field"
        self.used[base] += 1
        return base if self.used[base] == 1 else f"{base}_{self.used[base]}"


def _to_parts(slots: list[_Slot], total: int, namer: _Namer) -> list:
    parts: list = []
    stack: list[Tok] = []
    lit: list[str] = []

    def flush() -> None:
        if lit:
            parts.append("".join(lit))
            lit.clear()

    def ctx() -> str:
        for t in reversed(stack):
            if t.classes:
                return t.classes[-1]
            if t.name:
                return t.name
        return "field"

    i = 0
    while i < len(slots):
        s = slots[i]
        # group a maximal run of present-in-some, non-iter slots into one OPTIONAL block
        if s.present < total and not isinstance(s.item, _Iter):
            j = i
            while j < len(slots) and slots[j].present < total and not isinstance(slots[j].item, _Iter):
                j += 1
            run = slots[i:j]
            flush()
            body_total = max(s.present for s in run)
            parts.append(Hole(
                field=namer.name(ctx() + "_opt"), kind="opt",
                body=Template(parts=_to_parts(run, body_total, namer)),
                presence=statistics.mean(s.present / total for s in run),
            ))
            i = j
            continue
        if isinstance(s.item, _Iter):
            flush()
            counts = s.counts + [0] * (total - len(s.counts))
            parts.append(Hole(
                field=namer.name(ctx() + "_items"), kind="iter",
                item=_build_template(list(s.units), [], "item"),
                count=(min(counts), int(statistics.median(counts)), max(s.counts)),
                presence=s.present / total,
            ))
            i += 1
            continue
        tok = s.item
        if tok.kind == "open":
            stack.append(tok)
            _emit_tag(tok, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "void":
            _emit_tag(tok, s.attrsets, lit, parts, namer, flush)
        elif tok.kind == "close":
            if stack and stack[-1].name == tok.name:
                stack.pop()
            lit.append(tok.raw)
        elif tok.kind in ("text", "rawtext"):
            if len({r.strip() for r in s.raws}) <= 1:
                lit.append(tok.raw)
            else:
                flush()
                eh = embedded.match(stack[-1]) if stack and stack[-1].name == "script" else None
                parts.append(Hole(field=namer.name(ctx()), kind="var",
                                  content_kind="rich_html" if eh else "atomic",
                                  embedded=eh.name if eh else None,
                                  samples=tuple(r.strip() for r in s.raws[:3])))
        else:
            lit.append(tok.raw)
        i += 1
    flush()
    return parts


def _emit_tag(tok: Tok, attrsets: list[tuple], lit: list[str], parts: list, namer: _Namer, flush) -> None:
    """A FIXED tag is emitted verbatim; a tag with a varying attr becomes literal
    fragments around attr holes; a per-page-random attr (nonce/csrf) is dropped."""
    disp = _attr_disposition(attrsets)
    if not any(d in ("hole", "drop") for d in disp.values()):
        lit.append(tok.raw)                      # byte-faithful: nothing varies
        return
    base = tok.classes[-1] if tok.classes else tok.name
    lit.append(f"<{tok.name}")
    for name, value in tok.attrs:
        d = disp.get(name, "fixed")
        if d == "drop":
            continue
        if d == "hole":
            lit.append(f' {name}="')
            flush()
            vals = [dict(a).get(name) for a in attrsets if name in dict(a)]
            parts.append(Hole(field=namer.name(f"{base}_{name}"), kind="var",
                              samples=tuple(v for v in vals if v)[:3]))
            lit.append('"')
        else:
            lit.append(f' {name}="{value}"' if value else f" {name}")
    lit.append("/>" if tok.kind == "void" else ">")


def _attr_disposition(attrsets: list[tuple]) -> dict[str, str]:
    """Per attribute across pages: 'fixed' (constant) | 'hole' (data) | 'drop' (volatile)."""
    if len(attrsets) <= 1:
        return {}
    disp: dict[str, str] = {}
    for k in {k for a in attrsets for k, _ in a}:
        vals = [dict(a)[k] for a in attrsets if k in dict(a)]
        if len(set(vals)) <= 1 and len(vals) == len(attrsets):
            disp[k] = "fixed"
        elif is_volatile(vals):
            disp[k] = "drop"
        else:
            disp[k] = "hole"
    return disp


def _confidence(slots: list[_Slot], total: int) -> float:
    if not slots:
        return 0.0
    mean_presence = statistics.mean(s.present / total for s in slots)
    return round(mean_presence * min(1.0, total / _MIN_SAMPLES), 3)


# --------------------------------------------------------------------------- #
# Page-type clustering + URL patterns
# --------------------------------------------------------------------------- #
def _signature(toks: list[Tok]) -> frozenset[str]:
    paths: set[str] = set()
    stack: list[str] = []
    for t in toks:
        if t.kind == "open":
            stack.append(t.name)
            paths.add("/".join(stack))
        elif t.kind == "void":
            paths.add("/".join(stack + [t.name]))
        elif t.kind == "close" and stack:
            stack.pop()
    return frozenset(paths)


def _cluster(pages: list[list[Tok]]) -> list[list[int]]:
    sigs = [_signature(p) for p in pages]
    clusters: list[list[int]] = []
    reps: list[frozenset[str]] = []
    for idx, sig in enumerate(sigs):
        for ci, rep in enumerate(reps):
            if len(sig & rep) / (len(sig | rep) or 1) >= _CLUSTER_JACCARD:
                clusters[ci].append(idx)
                break
        else:
            clusters.append([idx])
            reps.append(sig)
    return clusters


def _url_patterns(urls: list[str]) -> list[str]:
    pats = set()
    for url in urls:
        if not url:
            continue
        segs = [s for s in urlparse(url).path.split("/") if s]
        pats.add("/" + "/".join("*" if _variable(s) else s for s in segs))
    return sorted(pats)


def _variable(seg: str) -> bool:
    return any(c.isdigit() for c in seg) or len(seg) > 24


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def induce(samples: Iterable[dict | str]) -> list[Template]:
    """Induce one wrapper template per page-type cluster from raw HTML samples."""
    pages: list[list[Tok]] = []
    urls: list[str] = []
    for sample in samples:
        if isinstance(sample, str):
            html, url = sample, ""
        elif isinstance(sample, dict):
            html = str(sample.get("html") or sample.get("raw_html") or "")
            url = str(sample.get("url") or "")
        else:
            continue
        if not html.strip():
            continue
        pages.append(tokenize(html))
        urls.append(url)
    if not pages:
        return []
    templates = [
        _build_template([pages[i] for i in members], [urls[i] for i in members], f"type-{ci}")
        for ci, members in enumerate(_cluster(pages))
    ]
    templates.sort(key=lambda t: t.sample_count, reverse=True)
    return templates
