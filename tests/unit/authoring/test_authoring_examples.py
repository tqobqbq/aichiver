"""Execute the published deferral example against the real SDK exception."""

from pathlib import Path
import re

from site_package_sdk import RateLimitDeferred


def test_documented_periodic_handler_accepts_the_sdk_rate_limit_exception():
    document = Path(__file__).resolve().parents[3] / "docs" / "script-authoring.md"
    example = next(block for block in re.findall(r"```python\n(.*?)```", document.read_text(), re.S)
                   if "def refresh():" in block and "except RateLimitDeferred" in block)

    def limited():
        raise RateLimitDeferred("example.org", 37.2, 1)

    namespace = {"refresh_one": limited}
    exec(compile(example, str(document), "exec"), namespace)
    result = namespace["refresh"]()
    assert result.outcome == "deferred"
    assert result.retry_after_seconds == 38
