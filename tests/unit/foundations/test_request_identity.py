from __future__ import annotations

import pytest
from pydantic import ValidationError

import aichiver.request_identity as request_identity_module
from aichiver.http_content_type import normalize_content_type_header
from aichiver.request_identity import (
    MULTIPART_BOUNDARY,
    NormalizedRequestIdentity,
    normalize_request_identity,
)
from aichiver.config import Settings


def _multipart_body(boundary: str, *, newline: bytes = b"\r\n") -> bytes:
    marker = boundary.encode("ascii")
    return newline.join(
        (
            b"preamble",
            b"--" + marker,
            b'Content-Disposition: form-data; name="upload"',
            b"Content-Type: application/octet-stream",
            b"",
            b"payload bytes stay byte-exact",
            b"--" + marker + b"--\t",
            b"epilogue",
        )
    )


def test_non_multipart_identity_preserves_body_bytes() -> None:
    body = b' {"field": 1}\x00 '

    identity = normalize_request_identity(
        " Application/JSON ; Charset=UTF-8 ",
        body,
    )

    assert identity == NormalizedRequestIdentity(
        content_type='application/json; charset="UTF-8"',
        body=body,
    )


def test_post_replay_identity_is_not_limited_by_capture_header_bound() -> None:
    profile = "x" * 300

    identity = normalize_request_identity(
        f'multipart/mixed; boundary=source; profile="{profile}"',
        b"--source--\r\n",
    )

    assert identity.content_type == (
        f'multipart/mixed; profile="{profile}"; boundary'
    )
    assert identity.body == b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"--\r\n"


def test_long_replay_boundary_matches_a_capture_validated_at_the_input_boundary() -> None:
    from site_package_sdk import FetchRequest

    profile = "x" * 216
    captured = FetchRequest(
        "https://example.com/form", method="POST",
        body=_multipart_body("a"),
        content_type=f'multipart/form-data; boundary=a; x="{profile}"',
    )
    replay_boundary = "BrowserBoundaryForTheSameArchivedEntity"
    replay_type = f'multipart/form-data; boundary={replay_boundary}; x="{profile}"'
    assert len(captured.content_type) == 255
    assert len(normalize_content_type_header(replay_type)) > 255
    assert normalize_request_identity(captured.content_type, captured.body) == normalize_request_identity(
        replay_type, _multipart_body(replay_boundary),
    )
    with pytest.raises(ValueError, match="at most 255"):
        FetchRequest("https://example.com/form", method="POST", content_type=replay_type)


def test_boundary_parameter_on_non_multipart_triggers_the_same_normalization() -> None:
    body = b"--random--"

    identity = normalize_request_identity(
        "application/example; boundary=random",
        body,
    )

    assert identity.content_type == "application/example; boundary"
    assert identity.body == b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"--"


def test_invalid_boundary_on_non_multipart_is_still_a_parameter_error() -> None:
    with pytest.raises(ValueError, match="contains invalid characters"):
        normalize_request_identity(
            'application/example; boundary="not[an]rfc-boundary"',
            b"opaque",
        )


def test_general_content_type_parameter_order_has_one_canonical_identity() -> None:
    first = normalize_content_type_header(
        'Text/Example; Profile="Case;Sensitive"; CHARSET=UTF-8; Version=V2'
    )
    second = normalize_content_type_header(
        'text/example; version=V2; charset=UTF-8; profile="Case;Sensitive"'
    )

    assert first == second
    assert first == (
        'text/example; charset="UTF-8"; profile="Case;Sensitive"; version="V2"'
    )


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain; charset=UTF-8; CHARSET=ascii",
        "application/example; version=one; version=two",
    ],
)
def test_duplicate_content_type_parameter_names_are_rejected(
    content_type: str,
) -> None:
    with pytest.raises(ValueError, match="duplicate parameter name"):
        normalize_content_type_header(content_type)


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain; title*=utf-8''hello%20world",
        "text/plain; title*0*=utf-8''hello%20; title*1*=world",
    ],
)
def test_rfc2231_parameters_are_rejected_instead_of_silently_merged(
    content_type: str,
) -> None:
    with pytest.raises(ValueError, match="RFC 2231"):
        normalize_content_type_header(content_type)


def test_sorted_parameters_preserve_value_case_quotes_and_boundary() -> None:
    normalized = normalize_content_type_header(
        'multipart/form-data; z=UPPER; boundary="AaB03X"; a="Quoted Value"'
    )

    assert normalized == (
        'multipart/form-data; a="Quoted Value"; boundary="AaB03X"; z="UPPER"'
    )


def test_random_multipart_boundaries_collapse_to_one_request_identity() -> None:
    first_boundary = "BrowserBoundaryABC123"
    second_boundary = "BrowserBoundaryXYZ987"

    first = normalize_request_identity(
        f'multipart/form-data; z=last; boundary="{first_boundary}"; a=first',
        _multipart_body(first_boundary),
    )
    second = normalize_request_identity(
        f"MULTIPART/FORM-DATA; A=first; BOUNDARY={second_boundary}; Z=last",
        _multipart_body(second_boundary),
    )

    assert first == second
    assert first.content_type == (
        'multipart/form-data; a="first"; z="last"; boundary'
    )
    assert b"--BrowserBoundary" not in first.body
    assert b"payload ------Aichiver" not in first.body
    assert first.body.count((b"--" + MULTIPART_BOUNDARY.encode("ascii"))) == 2


def test_boundary_text_outside_delimiter_lines_remains_byte_exact() -> None:
    boundary = "BrowserBoundaryABC123"
    body = _multipart_body(boundary).replace(
        b"payload bytes stay byte-exact",
        b"payload --BrowserBoundaryABC123 stays byte-exact",
    )

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={boundary}",
        body,
    )

    assert b"payload --BrowserBoundaryABC123 stays byte-exact" in identity.body


@pytest.mark.parametrize("delimiter_suffix", [b"", b"--", b"not-a-delimiter"])
def test_fixed_boundary_prefix_inside_part_payload_does_not_reject_archive(
    delimiter_suffix: bytes,
) -> None:
    source = "BrowserBoundaryABC123"
    collision = b"--" + MULTIPART_BOUNDARY.encode("ascii") + delimiter_suffix
    body = _multipart_body(source).replace(
        b"payload bytes stay byte-exact",
        b"before\r\n" + collision + b"\r\nafter",
    )

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={source}",
        body,
    )

    assert b"before\r\n" + collision + b"\r\nafter" in identity.body


def test_fixed_boundary_prefix_in_epilogue_is_preserved() -> None:
    source = "BrowserBoundaryABC123"
    epilogue = b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"\r\nignored"
    body = _multipart_body(source).replace(b"epilogue", epilogue)

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={source}",
        body,
    )

    assert identity.body.endswith(epilogue)
    assert b"--" + source.encode("ascii") not in identity.body


def test_fixed_boundary_identity_normalization_is_idempotent() -> None:
    source = "BrowserBoundaryABC123"

    first = normalize_request_identity(
        f"multipart/form-data; boundary={source}",
        _multipart_body(source),
    )
    second = normalize_request_identity(
        f'multipart/form-data; boundary="{MULTIPART_BOUNDARY}"',
        first.body,
    )

    assert second == first


@pytest.mark.parametrize("media_type", ["multipart/mixed", "application/example"])
def test_existing_fixed_top_boundary_does_not_reinterpret_payload_framing(
    media_type: str,
) -> None:
    source = "BrowserBoundaryABC123"
    fixed = MULTIPART_BOUNDARY.encode("ascii")
    body = (
        b"--BrowserBoundaryABC123\r\n"
        b"Content-Type: text/plain\r\n\r\n"
        b"payload before canonical-looking line\r\n--"
        + fixed
        + b"\r\n"
        b"Content-Type: application/example; boundary=payload-child\r\n\r\n"
        b"--payload-child--\r\n"
        b"--BrowserBoundaryABC123--\r\n"
    )

    first = normalize_request_identity(
        f"{media_type}; boundary={source}",
        body,
    )
    second = normalize_request_identity(
        f'{media_type}; boundary="{MULTIPART_BOUNDARY}"',
        first.body,
    )

    assert second == first
    assert b"boundary=payload-child" in second.body
    assert b"--payload-child--\r\n" in second.body


def test_existing_fixed_boundary_allows_non_delimiter_prefix_in_payload() -> None:
    prefix_text = b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"not-a-delimiter"
    body = _multipart_body(MULTIPART_BOUNDARY).replace(
        b"payload bytes stay byte-exact",
        prefix_text,
    )

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={MULTIPART_BOUNDARY}",
        body,
    )

    assert identity.body == body
    assert prefix_text in identity.body


def test_multipart_normalization_preserves_line_endings_and_transport_padding() -> None:
    body = _multipart_body("a:b?c", newline=b"\n")

    identity = normalize_request_identity(
        'multipart/mixed; boundary="a:b?c"',
        body,
    )

    assert b"\r" not in identity.body
    assert (b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"--\t\n") in identity.body
    assert identity.content_type == "multipart/mixed; boundary"


def test_quoted_pair_in_top_boundary_is_decoded_before_body_matching() -> None:
    identity = normalize_request_identity(
        r'multipart/mixed; boundary="in\:ner"',
        b"--in:ner--\r\n",
    )

    assert identity.content_type == "multipart/mixed; boundary"
    assert identity.body == (
        b"--" + MULTIPART_BOUNDARY.encode("ascii") + b"--\r\n"
    )


def test_unquoted_backslash_does_not_gain_quoted_pair_semantics() -> None:
    with pytest.raises(ValueError, match="invalid characters"):
        normalize_request_identity(
            r"multipart/mixed; boundary=in\:ner",
            b"--in:ner--\r\n",
        )


@pytest.mark.parametrize(
    "content_type",
    [
        r'multipart/mixed; boundary="in\[ner"',
        r'multipart/mixed; boundary="inner\\"',
        r'multipart/mixed; boundary="inner\"',
    ],
)
def test_quoted_pair_boundary_still_rejects_invalid_decoded_values(
    content_type: str,
) -> None:
    with pytest.raises(ValueError):
        normalize_request_identity(
            content_type,
            b"opaque",
        )


def test_lone_carriage_return_in_payload_is_not_a_delimiter_line() -> None:
    source = "BrowserBoundaryABC123"
    source_marker = source.encode("ascii")
    fixed_marker = MULTIPART_BOUNDARY.encode("ascii")
    body = (
        b"--"
        + source_marker
        + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
        + b"before\r--"
        + source_marker
        + b"--\r\nstill payload\r\n--"
        + source_marker
        + b"--\r\n"
    )

    identity = normalize_request_identity(
        f"multipart/mixed; boundary={source}",
        body,
    )

    assert identity.body == (
        b"--"
        + fixed_marker
        + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
        + b"before\r--"
        + source_marker
        + b"--\r\nstill payload\r\n--"
        + fixed_marker
        + b"--\r\n"
    )


def test_truncated_multipart_prefix_is_normalized_without_a_closing_delimiter() -> None:
    source = "StreamBoundary"
    body = (
        b"--StreamBoundary\r\nContent-Type: image/jpeg\r\n\r\n"
        b"partial jpeg bytes\r\n--StreamBoundary\r\n"
        b"Content-Type: image/jpeg\r\n\r\npartial second frame"
    )

    identity = normalize_request_identity(
        f"multipart/x-mixed-replace; boundary={source}",
        body,
    )

    assert identity.content_type == "multipart/x-mixed-replace; boundary"
    assert identity.body.count(b"--" + MULTIPART_BOUNDARY.encode("ascii")) == 2
    assert b"--StreamBoundary" not in identity.body
    assert identity.body.endswith(b"partial second frame")


def test_truncated_multipart_before_first_delimiter_is_archived_byte_exact() -> None:
    body = b"preamble or a response prefix cut before its first delimiter"

    identity = normalize_request_identity(
        "multipart/mixed; boundary=source",
        body,
    )

    assert identity == NormalizedRequestIdentity(
        content_type="multipart/mixed; boundary",
        body=body,
    )


def test_nested_multipart_with_distinct_boundary_is_recursively_normalized() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: multipart/mixed; boundary=inner\r\n\r\n"
        b"--inner\r\nContent-Type: text/plain\r\n\r\ninside\r\n"
        b"--inner--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/related; boundary=outer",
        body,
    )

    fixed = MULTIPART_BOUNDARY.encode("ascii")
    inner = b"1" + fixed
    assert identity.content_type == "multipart/related; boundary"
    assert identity.body.count(b"--" + fixed) == 2
    assert b"Content-Type: multipart/mixed; boundary=" + inner in identity.body
    assert b"--" + inner + b"\r\n" in identity.body
    assert b"--" + inner + b"--\r\n" in identity.body
    assert b"--outer" not in identity.body
    assert b"--inner" not in identity.body


def test_folded_nested_content_type_rewrites_only_its_boundary_value() -> None:
    body = (
        b"--outer\r\n"
        b"X-Keep: byte-exact\r\n"
        b"cOnTenT-TyPe: multipart/mixed; profile=Keep;\r\n"
        b'\tBoUnDaRy = "inner"\r\n\r\n'
        b"--inner\r\nContent-Type: text/plain\r\n\r\ninside\r\n"
        b"--inner--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/related; boundary=outer",
        body,
    )

    canonical = b"1" + MULTIPART_BOUNDARY.encode("ascii")
    assert b"X-Keep: byte-exact\r\n" in identity.body
    assert b"cOnTenT-TyPe: multipart/mixed; profile=Keep;\r\n" in identity.body
    assert b'\tBoUnDaRy = "' + canonical + b'"\r\n' in identity.body
    assert b"--" + canonical + b"\r\n" in identity.body
    assert b"--" + canonical + b"--\r\n" in identity.body


@pytest.mark.parametrize(
    "nested_header",
    [
        b'Content-Type: multipart/mixed; boundary="in\\:ner"\r\n',
        b'Content-Type: multipart/mixed; profile=keep;\r\n'
        b'\tboundary="in\\:ner"\r\n',
    ],
)
def test_quoted_pair_nested_boundary_rewrites_the_complete_raw_span(
    nested_header: bytes,
) -> None:
    body = (
        b"--outer\r\n"
        + nested_header
        + b"\r\n--in:ner--\r\n--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/related; boundary=outer",
        body,
    )

    canonical = b"1" + MULTIPART_BOUNDARY.encode("ascii")
    assert b'in\\:ner' not in identity.body
    assert b'boundary="' + canonical + b'"' in identity.body
    assert b"--" + canonical + b"--\r\n" in identity.body


def test_same_nested_boundary_has_no_recoverable_layer_distinction() -> None:
    body = (
        b"--same\r\n"
        b"Content-Type: multipart/mixed; boundary=same\r\n\r\n"
        b"--same\r\nContent-Type: text/plain\r\n\r\ninside\r\n"
        b"--same--\r\n"
        b"--same--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/related; boundary=same",
        body,
    )

    fixed_prefix = b"--" + MULTIPART_BOUNDARY.encode("ascii")
    # MIME cannot tell the alleged inner delimiters from outer delimiters.  The
    # first closing line therefore closes the top-level entity; the final line
    # is top-level epilogue and remains byte-exact.
    assert identity.body.count(fixed_prefix) == 3
    assert identity.body.endswith(b"--same--\r\n")
    assert (
        b"Content-Type: multipart/mixed; boundary="
        + MULTIPART_BOUNDARY.encode("ascii")
        in identity.body
    )


@pytest.mark.parametrize(
    ("outer", "inner", "ambiguous_canonical_line"),
    [
        ("ancestor", "ancestor--", b"--" + MULTIPART_BOUNDARY.encode() + b"--\r\n"),
        ("ancestor--", "ancestor", b"--" + MULTIPART_BOUNDARY.encode() + b"\r\n"),
    ],
)
def test_dash_suffixed_source_tokens_keep_shallowest_ancestor_priority(
    outer: str,
    inner: str,
    ambiguous_canonical_line: bytes,
) -> None:
    ambiguous_source_line = inner if inner.endswith("--") else outer
    body = (
        b"--"
        + outer.encode("ascii")
        + b"\r\nContent-Type: multipart/mixed; boundary="
        + inner.encode("ascii")
        + b"\r\n\r\n--"
        + ambiguous_source_line.encode("ascii")
        + b"\r\n"
    )

    identity = normalize_request_identity(
        f"multipart/related; boundary={outer}",
        body,
    )

    inner_canonical = b"1" + MULTIPART_BOUNDARY.encode("ascii")
    assert b"boundary=" + inner_canonical in identity.body
    assert identity.body.endswith(ambiguous_canonical_line)


def test_deep_boundaries_use_discovery_indices_and_siblings_reuse_mapping() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: multipart/mixed; boundary=inner\r\n\r\n"
        b"--inner\r\n"
        b"Content-Type: application/example; boundary=deep\r\n\r\n"
        b"--deep\r\nContent-Type: text/plain\r\n\r\ndeep payload\r\n"
        b"--deep--\r\n"
        b"--inner--\r\n"
        b"--outer\r\n"
        b"Content-Type: multipart/mixed; boundary=inner\r\n\r\n"
        b"--inner\r\nContent-Type: text/plain\r\n\r\nsibling payload\r\n"
        b"--inner--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/related; boundary=outer",
        body,
    )

    fixed = MULTIPART_BOUNDARY.encode("ascii")
    inner = b"1" + fixed
    deep = b"2" + fixed
    assert identity.body.count(b"boundary=" + inner) == 2
    assert identity.body.count(b"--" + inner) == 4
    assert identity.body.count(b"boundary=" + deep) == 1
    assert identity.body.count(b"--" + deep) == 2
    assert b"--inner" not in identity.body
    assert b"--deep" not in identity.body


def test_payload_content_type_and_delimiter_like_lines_are_not_discovered() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: text/plain\r\n\r\n"
        b"Content-Type: multipart/mixed; boundary=payload\r\n"
        b"\r\n--payload\r\nordinary payload\r\n--payload--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/mixed; boundary=outer",
        body,
    )

    assert b"Content-Type: multipart/mixed; boundary=payload" in identity.body
    assert b"--payload\r\n" in identity.body
    assert b"--payload--\r\n" in identity.body


def test_non_multipart_nested_content_type_with_boundary_is_structural() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: application/example; boundary=child\r\n\r\n"
        b"--child\r\nContent-Type: text/plain\r\n\r\ndata\r\n"
        b"--child--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "application/root; boundary=outer",
        body,
    )

    fixed = MULTIPART_BOUNDARY.encode("ascii")
    child = b"1" + fixed
    assert identity.content_type == "application/root; boundary"
    assert b"Content-Type: application/example; boundary=" + child in identity.body
    assert b"--" + child + b"\r\n" in identity.body
    assert b"--" + child + b"--\r\n" in identity.body


def test_truncated_part_header_is_preserved_without_child_discovery() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: multipart/mixed; boundary=inner\r\n"
        b"X-Truncated: yes"
    )

    identity = normalize_request_identity(
        "multipart/mixed; boundary=outer",
        body,
    )

    assert identity.body == (
        b"--"
        + MULTIPART_BOUNDARY.encode("ascii")
        + b"\r\n"
        + b"Content-Type: multipart/mixed; boundary=inner\r\n"
        + b"X-Truncated: yes"
    )


def test_delimiter_before_header_terminator_is_still_normalized() -> None:
    body = (
        b"--outer\r\n"
        b"Content-Type: text/plain\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/mixed; boundary=outer",
        body,
    )

    fixed = MULTIPART_BOUNDARY.encode("ascii")
    assert identity.body == (
        b"--" + fixed + b"\r\n"
        b"Content-Type: text/plain\r\n"
        b"--" + fixed + b"--\r\n"
    )


def test_boundary_mapping_hard_limit_keeps_subtree_opaque(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(request_identity_module, "_MAX_CANONICAL_BOUNDARIES", 1)
    body = (
        b"--outer\r\n"
        b"Content-Type: multipart/mixed; boundary=inner\r\n\r\n"
        b"--inner\r\nContent-Type: text/plain\r\n\r\ndata\r\n"
        b"--inner--\r\n"
        b"--outer--\r\n"
    )

    identity = normalize_request_identity(
        "multipart/mixed; boundary=outer",
        body,
    )

    assert b"Content-Type: multipart/mixed; boundary=inner" in identity.body
    assert b"--inner\r\n" in identity.body
    assert b"--inner--\r\n" in identity.body
    assert identity.body.count(b"--" + MULTIPART_BOUNDARY.encode("ascii")) == 2


def test_boundaryless_multipart_is_archived_without_body_or_header_changes() -> None:
    content_type = 'multipart/mixed; profile="stream"'
    body = b"opaque multipart-like bytes\r\n--undeclared--\r\n"

    identity = normalize_request_identity(content_type, body)

    assert identity == NormalizedRequestIdentity(
        content_type=content_type,
        body=body,
    )


@pytest.mark.parametrize(
    ("content_type", "body", "message"),
    [
        (
            "multipart/form-data; boundary=one; boundary=two",
            b"--one--",
            "duplicate parameter name",
        ),
        (
            'multipart/form-data; boundary="source "',
            b"--source--",
            "contains invalid characters",
        ),
    ],
)
def test_invalid_multipart_identity_is_rejected(
    content_type: str,
    body: bytes,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_request_identity(
            content_type,
            body,
        )


def test_body_normalizer_does_not_treat_external_bare_boundary_as_marker() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        normalize_request_identity(
            "multipart/related; boundary",
            b"--anything--",
        )


def test_external_empty_boundary_is_not_a_source_marker() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        normalize_request_identity(
            "multipart/related; boundary=",
            b"--anything--",
        )


def test_settings_require_distinct_pathless_browser_origins() -> None:
    with pytest.raises(ValidationError, match="browser origins must be pairwise distinct"):
        Settings(
            _env_file=None,
            app_origin="https://archive.example",
            replay_origin="https://archive.example:443",
        )
    with pytest.raises(ValidationError, match="without a path"):
        Settings(_env_file=None, replay_origin="https://replay.example/payload")
