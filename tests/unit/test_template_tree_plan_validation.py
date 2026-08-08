import pytest

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


def _compile(template: Template):
    return compile_codec_html(to_codec_html(template), cache=False)


def test_compile_rejects_derive_sources_that_are_not_available_yet() -> None:
    template = Template(
        parts=[
            "<main><i>",
            Hole(field="derived", derive=["identity", {"field": "later"}]),
            "</i><b>",
            Hole(field="later"),
            "</b></main>",
        ]
    )

    with pytest.raises(ValueError, match="unavailable earlier fields.*later"):
        _compile(template)


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ("invalid", "must be an object"),
        ({"match": "fuzzy"}, "match mode"),
        ({"on_fail": "continue"}, "failure policy"),
        ({"extra": True}, "unknown key"),
        ({"fn": ["upper", {"field": "title"}]}, "conflicts with its hole"),
    ],
)
def test_compile_rejects_malformed_derive_rules(rule: object, message: str) -> None:
    template = Template(
        parts=[
            "<h1>",
            Hole(field="title"),
            "</h1><b>",
            Hole(field="copy", derive=["identity", {"field": "title"}]),
            "</b>",
        ],
        meta={"derives": {"copy": rule}},
    )

    with pytest.raises(ValueError, match=message):
        _compile(template)


@pytest.mark.parametrize(
    "spec",
    [
        "invalid",
        {"type": "bytes"},
        {"type": "string", "charset": "anything"},
        {"type": "string", "min_len": 5, "max_len": 4},
        {"type": "number", "range": [2, 1]},
        {"type": "number", "charset": "hex"},
    ],
)
def test_compile_rejects_malformed_volatile_specs(spec: object) -> None:
    template = Template(
        parts=["<input value=\"", Hole(field="token", volatile=True), "\">"],
        meta={"volatiles": {"token": spec}},
    )

    with pytest.raises(ValueError, match="volatile"):
        _compile(template)


@pytest.mark.parametrize(
    ("handler", "alignment", "message"),
    [
        ("json", None, "non-empty object"),
        ("unknown", {"data_paths": []}, "unknown embedded handler"),
        ("json", {"unknown": []}, "unknown key"),
        (
            "json",
            {"data_paths": ["id"], "path_fields": {"other": "item_id"}},
            "absent from data_paths",
        ),
        (
            "json",
            {"data_paths": ["payload~id"], "decode": []},
            "lacks its decode parent",
        ),
    ],
)
def test_compile_rejects_invalid_embedded_alignment(
    handler: str,
    alignment: object,
    message: str,
) -> None:
    template = Template(
        parts=[
            "<script>",
            Hole(
                field="state",
                content_kind="rich_html",
                embedded=handler,
                embedded_align=alignment,
            ),
            "</script>",
        ]
    )

    with pytest.raises(ValueError, match=message):
        _compile(template)


def test_compile_rejects_conflicting_hole_roles() -> None:
    template = Template(
        parts=[
            "<i>",
            Hole(
                field="value",
                derive=["identity", {"field": "source"}],
                volatile=True,
            ),
            "</i>",
        ]
    )

    with pytest.raises(ValueError, match="conflicting roles"):
        _compile(template)
