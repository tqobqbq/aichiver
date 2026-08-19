from __future__ import annotations

import pytest

from aichiver.site_ai.source.contracts import (
    CandidateContractError,
    is_candidate_digest,
    require_candidate_digest,
)


@pytest.mark.parametrize("digest", ("0" * 64, "abcdef0123456789" * 4))
def test_candidate_digest_contract_accepts_lowercase_sha256(digest: str) -> None:
    assert is_candidate_digest(digest) is True
    assert require_candidate_digest(digest) == digest


@pytest.mark.parametrize(
    "digest",
    (None, "", "A" * 64, "a" * 63, "g" * 64, 7, True),
)
def test_candidate_digest_contract_rejects_every_other_shape(digest: object) -> None:
    assert is_candidate_digest(digest) is False
    with pytest.raises(
        CandidateContractError,
        match="candidate digest must be lowercase SHA-256",
    ):
        require_candidate_digest(digest)
