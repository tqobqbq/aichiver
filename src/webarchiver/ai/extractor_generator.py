from __future__ import annotations

"""Legacy compatibility wrapper for script-generation.

New code should import :func:`generate_script` from
``webarchiver.ai.script_generator``.
"""

from webarchiver.ai.script_generator import generate_script


generate_extractor = generate_script
