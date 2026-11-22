import pytest

from site_package_sdk.template_tree.codec import to_codec_html
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.plan import compile_codec_html, compile_template


def _compile(template: Template):
    return compile_codec_html(to_codec_html(template), cache=False)


@pytest.mark.parametrize("compile_plan", [_compile, compile_template])
def test_record_assert_fields_use_the_same_normalization_for_validation_and_execution(compile_plan):
    template = Template(
        parts=["<p>", Hole(field="a"), "</p><b>", Hole(field="b"), "</b>"],
        meta={"record_asserts": [{"assert": "equal", "fields": [" a ", "b"]}]},
    )
    plan = compile_plan(template)

    assert assert_extract(plan, "<p>x</p><b>x</b>").status == "ok"
    result = assert_extract(plan, "<p>x</p><b>y</b>")
    assert result.status == "drift"
    assert not any(item.reason == "assert_field_missing" for item in result.drift)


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
        ({"match": " exact "}, "match mode"),
        ({"match": "numeric "}, "match mode"),
        ({"match": " numeric±0.1"}, "match mode"),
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


@pytest.mark.parametrize("tol", [" exact ", "numeric ", " numeric±0.1"])
def test_record_assert_tolerance_rejects_surrounding_whitespace(tol):
    template = Template(
        parts=["<p>", Hole(field="a"), "</p><b>", Hole(field="b"), "</b>"],
        meta={"record_asserts": [{"assert": "equal", "fields": ["a", "b"], "tol": tol}]},
    )
    with pytest.raises(ValueError, match="record_asserts.tol"):
        _compile(template)


def test_oneof_malformed_json_chunks_reaches_alignment_validation():
    carrier = Hole(
        field="state", content_kind="rich_html", embedded="json",
        embedded_align={
            "data_paths": ["name"],
            "string_parts": {"name": {"chunks": None}},
        },
    )
    template = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("json", Template(parts=["<script>", carrier, "</script>"])),
        ("text", Template(parts=["<p>", Hole(field="title"), "</p>"])),
    ])])

    with pytest.raises(ValueError, match="invalid embedded alignment.*must contain chunks"):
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
