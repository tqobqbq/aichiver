from __future__ import annotations

import pytest

from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.record_addresses import (
    StoredAddressCollisionError,
    duplicate_stored_record_addresses,
    validate_stored_record_addresses,
)


def test_coexisting_attr_holes_cannot_share_one_stored_address() -> None:
    template = Template(
        parts=[
            '<a title="',
            Hole(field="a_title"),
            '"><img title="',
            Hole(field="a_title"),
            '" alt="',
            Hole(field="a_title"),
            '"></a>',
        ]
    )

    [duplicate] = duplicate_stored_record_addresses(template)

    assert duplicate.address == "$.a_title"
    assert duplicate.count == 3
    assert duplicate.positions == ("root#0", "root#1", "root#2")
    with pytest.raises(StoredAddressCollisionError) as raised:
        validate_stored_record_addresses(template)
    assert "$.a_title x3[root#0,root#1,root#2]" in str(raised.value)
    assert "prove equal => keep first stored" in str(raised.value)
    assert "later unique identity derives" in str(raised.value)
    assert "No re-induction/literal edits" in str(raised.value)


def test_identity_derive_is_the_valid_equal_occurrence_repair() -> None:
    template = Template(
        parts=[
            "<main><h1>",
            Hole(field="title"),
            "</h1><span>",
            Hole(
                field="title_repeat",
                derive=["identity", {"field": "title"}],
            ),
            "</span></main>",
        ]
    )

    assert duplicate_stored_record_addresses(template) == ()
    compile_codec_html(to_codec_html(template), cache=False)


def test_same_leaf_name_is_valid_in_different_nested_record_scopes() -> None:
    template = Template(
        parts=[
            Hole(
                field="items",
                kind="iter",
                item=Template(parts=["<li>", Hole(field="title"), "</li>"]),
            ),
            Hole(
                field="details",
                kind="opt",
                body=Template(parts=["<aside>", Hole(field="title"), "</aside>"]),
            ),
        ]
    )

    assert duplicate_stored_record_addresses(template) == ()
    validate_stored_record_addresses(template)


def test_same_logical_address_is_valid_across_mutually_exclusive_oneof_arms() -> None:
    template = Template(
        parts=[
            Hole(
                field="variant",
                kind="oneof",
                arms=[
                    (
                        "camera",
                        Template(parts=["<article>", Hole(field="title"), "</article>"]),
                    ),
                    (
                        "lens",
                        Template(parts=["<section>", Hole(field="title"), "</section>"]),
                    ),
                ],
            )
        ]
    )

    assert duplicate_stored_record_addresses(template) == ()
    validate_stored_record_addresses(template)


def test_duplicate_inside_oneof_arm_is_not_hidden_by_other_arm_reuse() -> None:
    template = Template(
        parts=[
            Hole(
                field="variant",
                kind="oneof",
                arms=[
                    (
                        "camera",
                        Template(
                            parts=[
                                "<article><h1>",
                                Hole(field="title"),
                                "</h1><span>",
                                Hole(field="title"),
                                "</span></article>",
                            ]
                        ),
                    ),
                    (
                        "lens",
                        Template(parts=["<section>", Hole(field="title"), "</section>"]),
                    ),
                ],
            )
        ]
    )

    [duplicate] = duplicate_stored_record_addresses(template)

    assert duplicate.address == "$.variant.title"
    assert duplicate.count == 2
    assert duplicate.positions == (
        "root#0.arm[camera]#0",
        "root#0.arm[camera]#1",
    )


def test_scope_holes_are_record_transparent_when_finding_collisions() -> None:
    template = Template(
        parts=[
            Hole(
                field="left_scope",
                kind="scope",
                body=Template(parts=["<div>", Hole(field="title"), "</div>"]),
            ),
            Hole(
                field="right_scope",
                kind="scope",
                body=Template(parts=["<aside>", Hole(field="title"), "</aside>"]),
            ),
        ]
    )

    [duplicate] = duplicate_stored_record_addresses(template)

    assert duplicate.address == "$.title"
    assert duplicate.positions == ("root#0.body#0", "root#1.body#0")


def test_non_extracting_scope_has_no_stored_writes() -> None:
    template = Template(
        parts=[
            Hole(field="title"),
            Hole(
                field="ignored",
                kind="scope",
                body=Template(parts=["<aside>", Hole(field="title"), "</aside>"]),
                extract=False,
            ),
        ]
    )

    assert duplicate_stored_record_addresses(template) == ()
