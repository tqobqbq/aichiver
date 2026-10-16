import pytest

from site_package_sdk.template_tree import assert_extract, induce


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("</orphan><br><br>tail", [(1, 1, 2)]),
        ("prefix<i>x</i><i>y</i>", [(1, 3, 2)]),
        ("<a>x</a><b>y</b><a>z</a><b>w</b>", [(0, 6, 2)]),
        ("<a></a></orphan><a></a>", []),
    ],
)
def test_repeat_run_index_matches_balanced_span_semantics(html, expected):
    from site_package_sdk.template_tree.induce.repeat_candidates import _repeat_runs
    from site_package_sdk.template_tree.lex import tokenize

    runs = _repeat_runs(tokenize(html))

    assert [(run.start, run.width, run.count) for run in runs] == expected


def _article(title, author, date, body, tags):
    lis = "".join(f"<li>{t}</li>" for t in tags)
    return (
        f'<html><body><nav><a href="/">Home</a><a href="/about">About</a></nav>'
        f'<main><h1>{title}</h1><div class="meta"><span class="author">{author}</span><time>{date}</time></div>'
        f'<article><p>{body}</p></article><ul class="tags">{lis}</ul></main>'
        f"<footer>(c) 2026 Example Inc</footer></body></html>"
    )


def _samples(n=6):
    return [
        {
            "url": f"https://x.com/post/{i + 1}",
            "html": _article(
                f"Title {i} unique", f"Author{i}", f"2026-{i + 1:02d}-01",
                f"Body number {i} is sufficiently long and unique content here.",
                [f"t{j}" for j in range(3 + i % 3)],
            ),
        }
        for i in range(n)
    ]


def test_iterator_with_count_envelope_and_item_hole():
    t = induce(_samples())[0]
    it = t.fields["tags_items"]
    assert it.kind == "iter" and it.item is not None
    assert it.item.fields  # the <li> text is a hole inside the item
    assert it.count[0] >= 1 and it.count[2] >= it.count[0]


def test_iterator_pattern_is_scoped_to_its_parent_region():
    def page(i):
        rows = "".join(f'<li class="item">row {i}-{j}</li>' for j in range(3 + i % 2))
        return (
            '<html><body><main><section class="results"><ul>'
            f'{rows}</ul></section><aside class="summary"><ul>'
            f'<li class="item">summary {i}</li></ul></aside></main></body></html>'
        )

    pages = [page(i) for i in range(6)]
    t = induce(pages)[0]
    iterators = [hole for hole in t.walk_holes() if hole.kind == "iter"]

    assert len(iterators) == 1
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_single_sample_does_not_speculate_iterators():
    html = (
        '<html><head><meta name="description" content="x">'
        '<meta property="og:title" content="x"><meta charset="utf-8"></head>'
        '<body><main><div>one</div><div>two</div><div>three</div></main></body></html>'
    )

    t = induce([html])[0]

    assert not any(hole.kind == "iter" for hole in t.walk_holes())
    assert assert_extract(t, html).status == "ok"
