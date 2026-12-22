"""Shared by the free tests."""

import contextlib
import sys
from unittest import mock

import somni.store  # noqa: F401  (loads every part of the memory)


@contextlib.contextmanager
def patched(name, new=mock.DEFAULT, **kwargs):
    """Replace ``name`` in every somni module that has it. Each part of the memory imports the names it uses, so
    patching one module (or somni.store, which only passes names on) would leave the others as they were."""
    holders = [module for key, module in list(sys.modules.items())
               if key.startswith("somni.") and name in vars(module)]
    if not holders:
        raise AttributeError(f"no somni module has {name}")
    if new is mock.DEFAULT:
        new = mock.MagicMock(**kwargs)
    with contextlib.ExitStack() as stack:
        for module in holders:
            stack.enter_context(mock.patch.object(module, name, new))
        yield new
