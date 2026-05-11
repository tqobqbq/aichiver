"""Legacy compatibility module.

Prefer importing script generation helpers from
``webarchiver.application.script_generation``.
"""

from webarchiver.application.script_generation import (
    DEFAULT_GENERATED_DIR,
    generate_script_file,
    get_generated_scripts_dir,
    register_generated_script,
)

__all__ = [
    "DEFAULT_GENERATED_DIR",
    "generate_script_file",
    "get_generated_scripts_dir",
    "register_generated_script",
]
