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
from webarchiver.site_ai.template_tree.derive import evaluate
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.safety import is_volatile

_ITER_MIN = 3              # a unit repeating >= this in any one page is an iterator outright
_ITER_MIN_VARYING = 2      # >= this, plus a per-page count that varies across pages, is also an iterator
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
    """Unit signatures that are iterators: either repeating >= _ITER_MIN consecutively in
    some page, or repeating >= 2 with a per-page count that *varies* across pages. The
    cross-page test is what tells a real list (1 item here, 2 there) from a fixed pair of
    siblings (e.g. two nav links, always 2) — only the former becomes an iterator."""
    cand: set[tuple] = set()
    for toks in pages:
        n = len(toks)
        i = 0
        while i < n:
            found = False
            for w in range(1, (n - i) // _ITER_MIN_VARYING + 1):
                unit = toks[i:i + w]
                if not _balanced(unit):
                    continue
                reps = _count_reps(toks, i, w)
                if reps >= _ITER_MIN_VARYING:
                    cand.add(_unit_sig(unit))
                    i += w * reps
                    found = True
                    break
            if not found:
                i += 1
    return {sig for sig in cand if _is_iterator(sig, pages)}


def _is_iterator(sig: tuple, pages: list[list[Tok]]) -> bool:
    runs = [_max_run(toks, sig) for toks in pages]
    if any(r >= _ITER_MIN for r in runs):
        return True
    return len({r for r in runs if r}) > 1          # count varies across pages where present


def _max_run(toks: list[Tok], sig: tuple) -> int:
    """Longest consecutive repetition of ``sig``'s unit in one page (1 if it appears once)."""
    w, n = len(sig), len(toks)
    best = i = 0
    while i + w <= n:
        if tuple(t.key for t in toks[i:i + w]) == sig:
            reps = _count_reps(toks, i, w)
            best = max(best, reps)
            i += w * reps
        else:
            i += 1
    return best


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
    """Matched ``(i, j)`` index pairs of a longest common subsequence — Myers O(ND).

    For same-template pages the edit distance ``D`` is small, so this is near-linear,
    unlike a full ``(m+1)×(k+1)`` DP table (O(m·k) time *and* memory) that blows up on
    real 10⁴–10⁵-token pages.
    """
    n, m = len(a), len(b)
    if n == 0 or m == 0:
        return []
    off = n + m
    v = [0] * (2 * off + 1)
    trace: list[list[int]] = []
    for d in range(off + 1):
        trace.append(v.copy())
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v[off + k - 1] < v[off + k + 1]):
                x = v[off + k + 1]                  # extend the snake downward (skip b[y])
            else:
                x = v[off + k - 1] + 1              # extend rightward (skip a[x])
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[off + k] = x
            if x >= n and y >= m:
                return _backtrack(trace, off, n, m)
    return []


def _backtrack(trace: list[list[int]], off: int, n: int, m: int) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    x, y = n, m
    for d in range(len(trace) - 1, -1, -1):
        v = trace[d]
        k = x - y
        prev_k = k + 1 if (k == -d or (k != d and v[off + k - 1] < v[off + k + 1])) else k - 1
        prev_x = v[off + prev_k]
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:            # diagonal run = matched tokens
            pairs.append((x - 1, y - 1))
            x -= 1
            y -= 1
        x, y = prev_x, prev_y
    pairs.reverse()
    return pairs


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
    _propose_record_relations(tmpl)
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
                count=(min(counts), int(statistics.median(counts)), max(counts)),
                min_count=min(counts),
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
        elif tok.kind in ("text", "rawtext", "comment", "doctype"):
            if len({r.strip() for r in s.raws}) <= 1:
                lit.append(tok.raw)              # cross-page constant → verbatim literal
            else:                                # varying text / script body / comment / doctype → a hole
                flush()
                eh = embedded.match(stack[-1]) if stack and stack[-1].name == "script" else None
                align = _embedded_align(eh, s.raws) if eh else None
                _append_varying_hole(
                    parts,
                    Hole(
                        field=namer.name(ctx()),
                        kind="var",
                        content_kind="rich_html" if eh else "atomic",
                        embedded=eh.name if eh else None,
                        embedded_align=align,
                        samples=tuple(r.strip() for r in s.raws),
                    ),
                )
        i += 1
    flush()
    return parts


def _append_varying_hole(parts: list, hole: Hole) -> None:
    if not parts or hole.embedded or hole.content_kind != "atomic":
        parts.append(hole)
        return
    prev = parts[-1]
    if not (
        isinstance(prev, Hole)
        and prev.kind == "var"
        and prev.content_kind == "atomic"
        and prev.embedded is None
        and prev.derive is None
        and not prev.volatile
        and not prev.opaque
        and not prev.default
        and len(prev.samples) == len(hole.samples)
    ):
        parts.append(hole)
        return
    prev.samples = tuple(a + b for a, b in zip(prev.samples, hole.samples, strict=True))


def _embedded_align(handler, raws: list[str]) -> dict | None:
    """Split a varying JSON carrier across samples into constant paths (assert) vs data paths (§4.3)."""
    objs = [o for o in (handler.parse(r) for r in raws) if o is not None]
    if len(objs) < 2:
        return None
    a = embedded.align(objs)
    return a if (a["data_paths"] or a["constant"]) else None


def _emit_tag(tok: Tok, attrsets: list[tuple], lit: list[str], parts: list, namer: _Namer, flush) -> None:
    """Re-serialise a tag faithfully across pages. Identical-on-every-page → verbatim; a
    value that varies (with a stable name, order and quote) → an attr hole; if attribute
    names/order *or* quote chars differ across pages the whole attribute region becomes one
    hole (keeps ``<tag`` / ``>`` as stable anchors). Nothing is silently dropped — a
    per-page-random value is flagged volatile, not deleted."""
    shapes = {tuple(n for n, _, _ in a) for a in attrsets}
    disp = _attr_disposition(attrsets)
    clean = len(shapes) == 1 and not _mixed_quotes(attrsets)   # per-attr emit needs stable name+order+quote
    if clean and not any(d == "hole" for d in disp.values()):
        lit.append(tok.raw)                          # byte-faithful: nothing varies
        return
    base = tok.classes[-1] if tok.classes else tok.name
    end = "/>" if tok.raw.rstrip().endswith("/>") else ">"    # preserve the source's own closing
    if not clean:                                    # attr set/order/quote differs → one coarse attrs hole
        lit.append(f"<{tok.name}")
        flush()
        parts.append(Hole(field=namer.name(f"{base}_attrs"), kind="var",
                          samples=tuple(_attrs_text(a) for a in attrsets)))
        lit.append(end)
        return
    lit.append(f"<{tok.name}")
    for name, value, quote in tok.attrs:             # clean → per-attr structured emit
        if disp.get(name) != "hole":
            lit.append(_attr_text(name, value, quote))
            continue
        vals = [v for v in (_attr_value(a, name) for a in attrsets) if v]
        lit.append(f" {name}={quote}")               # quote is consistent across pages (else coarse)
        flush()
        parts.append(Hole(field=namer.name(f"{base}_{name}"), kind="var",
                          volatile=_is_volatile_values(vals), samples=tuple(vals)))
        lit.append(quote)
    lit.append(end)


def _propose_record_relations(template: Template) -> None:
    """Discover per-page value relations (§3.3/§6).

    Induction can safely propose only relations that hold for every aligned sample.
    Keep the first pass intentionally narrow: exact store-both equality and
    slugify-derived duplicates. The LLM can still remove or expand these in the
    authored codec.
    """
    holes = _relation_holes(template)
    if len(holes) < 2:
        return
    derived = _propose_slug_derives(template, holes)
    comparable = [hole for hole in holes if hole.field not in derived]
    _propose_equal_asserts(template, comparable)


def _relation_holes(template: Template) -> list[Hole]:
    out: list[Hole] = []
    for hole in template.holes():
        if (
            hole.kind == "var"
            and hole.content_kind == "atomic"
            and hole.stored
            and not hole.volatile
            and not hole.opaque
            and len(hole.samples) >= 2
            and all(str(value).strip() for value in hole.samples)
            and len(set(hole.samples)) > 1
        ):
            out.append(hole)
    return out


def _propose_slug_derives(template: Template, holes: list[Hole]) -> set[str]:
    derived: set[str] = set()
    derives = dict(template.meta.get("derives") or {}) if isinstance(template.meta.get("derives"), dict) else {}
    for target in holes:
        if target.derive is not None:
            derived.add(target.field)
            continue
        if not all(_slug_like(value) for value in target.samples):
            continue
        for source in holes:
            if source is target or len(source.samples) != len(target.samples):
                continue
            if all(_slug_like(value) for value in source.samples):
                continue
            spec = ["slugify", {"field": source.field}]
            records = [{source.field: value} for value in source.samples]
            projected = tuple(evaluate(spec, record) for record in records)
            if projected != target.samples:
                continue
            if all(src == dst for src, dst in zip(source.samples, target.samples, strict=True)):
                continue
            target.derive = spec
            derives.setdefault(target.field, {"fn": spec, "match": "exact", "on_fail": "hard_fail"})
            derived.add(target.field)
            break
    if derives:
        template.meta["derives"] = derives
    return derived


def _propose_equal_asserts(template: Template, holes: list[Hole]) -> None:
    asserts = list(template.meta.get("record_asserts") or []) if isinstance(template.meta.get("record_asserts"), list) else []
    existing = {
        tuple(spec.get("fields", ()))
        for spec in asserts
        if isinstance(spec, dict) and spec.get("assert") == "equal"
    }
    for i, left in enumerate(holes):
        for right in holes[i + 1:]:
            if len(left.samples) != len(right.samples):
                continue
            if left.samples != right.samples:
                continue
            fields = [left.field, right.field]
            key = tuple(fields)
            if key in existing:
                continue
            asserts.append({"assert": "equal", "fields": fields, "tol": "exact"})
            existing.add(key)
    if asserts:
        template.meta["record_asserts"] = asserts


def _slug_like(value: object) -> bool:
    text = str(value).strip()
    return bool(text) and text == text.lower() and all(c.isalnum() or c == "-" for c in text) and any(c == "-" for c in text)


def _attr_text(name: str, value: str, quote: str) -> str:
    """One attribute, byte-faithful: ``name`` / ``name=value`` / ``name="value"`` per source quoting."""
    return f" {name}={quote}{value}{quote}" if (value or quote) else f" {name}"


def _attr_value(attrs: tuple, name: str) -> str:
    return next((v for n, v, _ in attrs if n == name), "")


def _attrs_text(attrs: tuple) -> str:
    return "".join(_attr_text(n, v, q) for n, v, q in attrs)


def _mixed_quotes(attrsets: list[tuple]) -> bool:
    """True if some attribute uses different quote chars across pages (no stable anchor)."""
    names = {n for a in attrsets for n, _, _ in a}
    return any(len({q for a in attrsets for n, _, q in a if n == k}) > 1 for k in names)


def _attr_disposition(attrsets: list[tuple]) -> dict[str, str]:
    """Per attribute across pages: 'fixed' (present on all, constant) | 'hole' (else)."""
    if len(attrsets) <= 1:
        return {}
    disp: dict[str, str] = {}
    for k in {n for a in attrsets for n, _, _ in a}:
        present = [a for a in attrsets if any(n == k for n, _, _ in a)]
        vals = [_attr_value(a, k) for a in present]
        disp[k] = "fixed" if (len(present) == len(attrsets) and len(set(vals)) <= 1) else "hole"
    return disp


_URLISH = ("/", "http://", "https://", "#", "?", "./", "../", "mailto:", "tel:")


def _is_volatile_values(vals: list[str]) -> bool:
    """Propose volatile for per-page-random tokens, but never for URL-shaped data (§3.5)."""
    if any(v.startswith(_URLISH) or "/" in v for v in vals):
        return False
    return is_volatile(vals)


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
