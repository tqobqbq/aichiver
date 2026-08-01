from __future__ import annotations

import pytest
from pydantic import ValidationError

from webarchiver.request_identity import (
    NormalizedRequestIdentity,
    normalize_request_content_type_identity,
    normalize_request_identity,
)
from webarchiver.settings import Settings


FIXED_BOUNDARY = (
    "----WebArchiver-0123456789abcdef0123456789abcdef0123456789abcdef"
)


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


def test_boundary_parameter_on_non_multipart_media_type_is_not_special() -> None:
    body = b"--random--"

    identity = normalize_request_identity(
        "application/example; boundary=random",
        body,
    )

    assert identity.content_type == 'application/example; boundary="random"'
    assert identity.body == body


def test_random_multipart_boundaries_collapse_to_one_request_identity() -> None:
    first_boundary = "BrowserBoundaryABC123"
    second_boundary = "BrowserBoundaryXYZ987"

    first = normalize_request_identity(
        f'multipart/form-data; z=last; boundary="{first_boundary}"; a=first',
        _multipart_body(first_boundary),
        fixed_boundary=FIXED_BOUNDARY,
    )
    second = normalize_request_identity(
        f"MULTIPART/FORM-DATA; A=first; BOUNDARY={second_boundary}; Z=last",
        _multipart_body(second_boundary),
        fixed_boundary=FIXED_BOUNDARY,
    )

    assert first == second
    assert first.content_type == (
        'multipart/form-data; a="first"; z="last"'
    )
    assert b"--BrowserBoundary" not in first.body
    assert b"payload ------WebArchiver" not in first.body
    assert first.body.count((b"--" + FIXED_BOUNDARY.encode("ascii"))) == 2


def test_boundary_text_outside_delimiter_lines_remains_byte_exact() -> None:
    boundary = "BrowserBoundaryABC123"
    body = _multipart_body(boundary).replace(
        b"payload bytes stay byte-exact",
        b"payload --BrowserBoundaryABC123 stays byte-exact",
    )

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={boundary}",
        body,
        fixed_boundary=FIXED_BOUNDARY,
    )

    assert b"payload --BrowserBoundaryABC123 stays byte-exact" in identity.body


def test_fixed_boundary_collision_inside_part_payload_is_accepted_verbatim() -> None:
    source = "BrowserBoundaryABC123"
    collision = b"--" + FIXED_BOUNDARY.encode("ascii")
    body = _multipart_body(source).replace(
        b"payload bytes stay byte-exact",
        b"before\r\n" + collision + b"\r\nafter",
    )

    identity = normalize_request_identity(
        f"multipart/form-data; boundary={source}",
        body,
        fixed_boundary=FIXED_BOUNDARY,
    )

    assert b"before\r\n" + collision + b"\r\nafter" in identity.body
    assert identity.body.count(collision) == 3


def test_multipart_normalization_preserves_line_endings_and_transport_padding() -> None:
    body = _multipart_body("a:b?c", newline=b"\n")

    identity = normalize_request_identity(
        'multipart/mixed; boundary="a:b?c"',
        body,
        fixed_boundary=FIXED_BOUNDARY,
    )

    assert b"\r" not in identity.body
    assert (b"--" + FIXED_BOUNDARY.encode("ascii") + b"--\t\n") in identity.body
    assert identity.content_type == "multipart/mixed"


@pytest.mark.parametrize(
    ("content_type", "body", "message"),
    [
        (
            "multipart/form-data",
            b"",
            "exactly one boundary",
        ),
        (
            "multipart/form-data; boundary=one; boundary=two",
            b"--one--",
            "exactly one boundary",
        ),
        (
            "multipart/form-data; boundary=source",
            b"not a MIME body",
            "complete boundary-delimited",
        ),
        (
            "multipart/form-data; boundary=source",
            b"--source\r\nContent-Disposition: form-data; name=x\r\n\r\nx",
            "complete boundary-delimited",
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
            fixed_boundary=FIXED_BOUNDARY,
        )


def test_multipart_requires_a_configured_fixed_boundary() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        normalize_request_identity(
            "multipart/form-data; boundary=source",
            b"--source--",
        )


def test_endpoint_content_type_uses_the_same_boundary_free_identity() -> None:
    assert normalize_request_content_type_identity(
        'Multipart/Related; type="application/json"; boundary=source',
        fixed_boundary=FIXED_BOUNDARY,
    ) == 'multipart/related; type="application/json"'


def test_settings_rejects_short_or_non_token_fixed_boundaries() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        Settings(_env_file=None, multipart_boundary="short")
    with pytest.raises(ValidationError, match="invalid characters"):
        Settings(_env_file=None, multipart_boundary="x" * 40 + ":")


def test_settings_require_distinct_pathless_replay_origins() -> None:
    with pytest.raises(ValidationError, match="must be different origins"):
        Settings(
            _env_file=None,
            app_origin="https://archive.example",
            replay_origin="https://archive.example:443",
        )
    with pytest.raises(ValidationError, match="without a path"):
        Settings(_env_file=None, replay_origin="https://replay.example/payload")
