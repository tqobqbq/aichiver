from __future__ import annotations

import pytest
from migagent import default_profile


def test_adapter_choice_is_explicit_and_has_no_implicit_provider_fallback():
    with pytest.raises(ValueError, match="(?i)unsupported.*adapter"):
        default_profile("uninstalled-provider")
