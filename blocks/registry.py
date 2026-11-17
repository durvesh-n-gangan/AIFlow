"""Canonical import point for the block registry.

`from blocks import registry` then `registry.REGISTRY[...]` /
`registry.all_specs()`. Importing this module loads the builtin blocks.
"""
from .base import REGISTRY, all_specs, load_builtin  # noqa: F401

load_builtin()
