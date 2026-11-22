"""DOM-shape evidence, clustering, naming, and sample metadata."""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Iterable
from urllib.parse import urlparse

from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.induce.models import _Iter, _Slot, _StructuralChoice
from site_package_sdk.template_tree.lex import Tok, tokenize
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.plan import compile_template

_MIN_SAMPLES = 5

def _run_token_pages(slots: list[_Slot], total: int) -> tuple[list[list[Tok]], list[str]]:
    token_pages: list[list[Tok]] = [[] for _ in range(total)]
    for slot in slots:
        for page_index, item in slot.page_items.items():
            if not 0 <= page_index < total:
                continue
            if isinstance(item, Tok):
                token_pages[page_index].append(item)
            elif isinstance(item, _Iter):
                for item_index, unit in enumerate(item.units):
                    if item_index and len(item.separators) == len(item.units) - 1:
                        token_pages[page_index].extend(item.separators[item_index - 1])
                    token_pages[page_index].extend(unit)
    return token_pages, ["".join(token.raw for token in page) for page in token_pages]


def _dom_token_key(token: Tok) -> tuple | None:
    if token.kind in {"open", "void"}:
        return token.kind, token.name
    if token.kind == "close":
        return "close", token.name
    return None


def _compatible_shape_components(shapes: list[tuple]) -> list[list[int]]:
    unique: dict[tuple, list[int]] = defaultdict(list)
    for index, shape in enumerate(shapes):
        unique[shape].append(index)
    ordered = sorted(
        unique.items(),
        key=lambda item: (-len(item[1]), len(item[0]), repr(item[0])),
    )
    grouped: list[tuple[tuple, list[int]]] = []
    for shape, members in ordered:
        compatible = [
            index
            for index, (core, _core_members) in enumerate(grouped)
            if _is_subsequence(shape, core) or _is_subsequence(core, shape)
        ]
        if not compatible:
            grouped.append((shape, list(members)))
            continue
        target = max(
            compatible,
            key=lambda index: (
                _shape_similarity(shape, grouped[index][0]),
                len(grouped[index][1]),
                -index,
            ),
        )
        grouped[target][1].extend(members)
    return sorted(
        (sorted(members) for _core, members in grouped),
        key=lambda members: (repr(_component_core_shape(shapes, members)), tuple(members)),
    )


def _is_subsequence(left: tuple, right: tuple) -> bool:
    if len(left) > len(right):
        return False
    cursor = iter(right)
    return all(any(candidate == item for candidate in cursor) for item in left)


def _component_core_shape(shapes: list[tuple], members: list[int]) -> tuple:
    counts = Counter(shapes[index] for index in members)
    return min(counts, key=lambda shape: (-counts[shape], len(shape), repr(shape)))


def _shape_similarity(left: tuple, right: tuple) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def _stable_form_name(shape: tuple) -> str:
    """Return one readable structural name; callers fail closed on collision."""

    summary = _shape_summary(shape)
    return re.sub(r"[^A-Za-z0-9]+", "_", summary).strip("_") or "form"


def _shape_summary(shape: tuple) -> str:
    for item in shape:
        if item and item[0] in {"open", "void"}:
            return f"{item[1]}[{len(shape)}]"
        if item and item[0] == "iter" and item[1]:
            lead = next((part for part in item[1] if part and part[0] in {"open", "void"}), None)
            if lead is not None:
                return f"iter:{lead[1]}[{len(shape)}]"
    return f"dom[{len(shape)}]"


def _shape_evidence(shapes: list[tuple], members: list[int]) -> dict[str, object]:
    core = _component_core_shape(shapes, members)
    return {
        "samples": len(members),
        "dom": _shape_summary(core),
        "token_count": len(core),
    }


def _certified_forms(
    proposed: list[tuple[str, Template, list[int], tuple]],
    raw_pages: list[str],
) -> _StructuralChoice | str:
    proposed = sorted(proposed, key=lambda item: item[0])
    if len({name for name, _arm, _members, _shape in proposed}) != len(proposed):
        return "form_identity_collision"
    try:
        plans = [compile_template(arm) for _name, arm, _members, _shape in proposed]
    except ValueError:
        return "arm_routing_ambiguous"
    expected = {
        page_index: arm_index
        for arm_index, (_name, _arm, members, _shape) in enumerate(proposed)
        for page_index in members
    }
    for page_index, raw in enumerate(raw_pages):
        assigned = expected[page_index]
        if any(
            assert_extract(plan, raw).status == "ok"
            for arm_index, plan in enumerate(plans)
            if arm_index != assigned
        ):
            return "arm_routing_ambiguous"
    return _StructuralChoice(
        arms=[(name, arm) for name, arm, _members, _shape in proposed],
        evidence=[
            {"form": name, "samples": len(members), "dom": _shape_summary(shape)}
            for name, _arm, members, shape in proposed
        ],
    )


def _sample_presence(samples: tuple[str, ...]) -> float:
    return sum(bool(sample.strip()) for sample in samples) / len(samples) if samples else 1.0


def _signature(toks: list[Tok]) -> frozenset[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    stack: list[str] = []
    for t in toks:
        if t.kind == "open":
            stack.append(t.name)
            paths.add(tuple(stack[-2:]))
        elif t.kind == "void":
            paths.add(tuple((stack + [t.name])[-2:]))
        elif t.kind == "close" and stack:
            stack.pop()
    return frozenset(paths)


def _jaccard(left: frozenset, right: frozenset) -> float:
    return len(left & right) / (len(left | right) or 1)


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


def _read_samples(samples: Iterable[dict | str]) -> tuple[list[list[Tok]], list[str]]:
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
    return pages, urls


def _page_dom_shape(page: list[Tok]) -> tuple:
    return tuple(key for token in page if (key := _dom_token_key(token)) is not None)


def _rich_structural_envelope(pages: list[list[Tok]], urls: list[str]) -> Template | None:
    if not pages:
        return None
    prefix = 0
    shortest = min(len(page) for page in pages)
    while prefix < shortest and len({page[prefix].raw for page in pages}) == 1:
        prefix += 1
    suffix = 0
    while (
        suffix < shortest - prefix
        and len({page[len(page) - suffix - 1].raw for page in pages}) == 1
    ):
        suffix += 1
    before = "".join(token.raw for token in pages[0][:prefix])
    after = "".join(token.raw for token in pages[0][len(pages[0]) - suffix:]) if suffix else ""
    samples = tuple(
        "".join(token.raw for token in page[prefix:len(page) - suffix if suffix else len(page)])
        for page in pages
    )
    if not before and not after:
        return None
    template = Template(
        parts=[
            *([before] if before else []),
            Hole(
                field="page_structure",
                kind="var",
                content_kind="rich_html",
                samples=samples,
                presence=_sample_presence(samples),
            ),
            *([after] if after else []),
        ],
        page_type="type-0",
        sample_count=len(pages),
        confidence=round(min(0.6, len(pages) / _MIN_SAMPLES), 3),
        url_patterns=tuple(_url_patterns(urls)),
        meta={
            "structural_decisions": [{
                "field": "page_structure",
                "decision": "review",
                "fallback": "var",
                "reason": "no_repeated_certified_dom_forms",
                "variants": _raw_dom_evidence(pages),
                "prompt": "DOM differs; keep var unless these are stable repeated forms.",
            }],
        },
    )
    return template


def _raw_dom_evidence(pages: list[list[Tok]]) -> list[dict[str, object]]:
    grouped: defaultdict[tuple, int] = defaultdict(int)
    for page in pages:
        grouped[_page_dom_shape(page)] += 1
    return [
        {
            "samples": count,
            "dom": _shape_summary(shape),
            "token_count": len(shape),
        }
        for shape, count in sorted(grouped.items(), key=lambda item: repr(item[0]))
    ]


def _bisect_members(pages: list[list[Tok]], members: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    sigs = {index: _signature(pages[index]) for index in members}
    order = {index: _page_order_key(pages[index]) for index in members}
    pairs = [
        (
            _jaccard(sigs[left], sigs[right]),
            tuple(sorted((order[left], order[right]))),
            left,
            right,
        )
        for offset, left in enumerate(members)
        for right in members[offset + 1:]
    ]
    _score, _key, left_seed, right_seed = min(pairs)
    left = [left_seed]
    right = [right_seed]
    remaining = sorted(
        (index for index in members if index not in {left_seed, right_seed}),
        key=order.__getitem__,
    )
    for index in remaining:
        left_score = statistics.mean(_jaccard(sigs[index], sigs[member]) for member in left)
        right_score = statistics.mean(_jaccard(sigs[index], sigs[member]) for member in right)
        if left_score > right_score or (left_score == right_score and len(left) <= len(right)):
            left.append(index)
        else:
            right.append(index)
    return tuple(sorted(left, key=order.__getitem__)), tuple(sorted(right, key=order.__getitem__))


def _page_order_key(page: list[Tok]) -> tuple:
    raw = "".join(tok.raw for tok in page)
    return tuple(sorted(_signature(page))), len(raw), raw
