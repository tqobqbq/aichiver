from __future__ import annotations

import pytest

from aichiver.authoring.llm import create_llm_adapter


def test_adapter_choice_is_explicit_and_has_no_implicit_provider_fallback():
    with pytest.raises(ValueError, match="unsupported.*adapter"):
        create_llm_adapter("uninstalled-provider", None)
