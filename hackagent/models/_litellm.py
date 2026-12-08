# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""LiteLLM, imported quietly.

LiteLLM prints a banner of its own (``Give Feedback / Get Help``,
``LiteLLM.Info``, ``Provider List``) to stdout whenever it raises, outside
any logger and in colour codes, so it lands in every log file between the
real lines. The exception itself reaches the caller, which logs it; the
banner says nothing more, so it is switched off.
"""

from __future__ import annotations

import threading
from types import ModuleType
from typing import Optional


def litellm() -> ModuleType:
    """The ``litellm`` module, with its stdout banner off."""
    import litellm as module

    module.suppress_debug_info = True
    return module


_preloading: Optional[threading.Thread] = None
_preload_lock = threading.Lock()


def preload() -> None:
    """Start importing LiteLLM on a thread of its own, once.

    The import takes seconds (more from a network filesystem). Made by the
    first model call, it would hold up the campaign's event loop; started
    early, it runs while the campaign loads its goals and models.
    """
    global _preloading
    with _preload_lock:
        if _preloading is None:
            _preloading = threading.Thread(
                target=_import_quietly, name="hackagent-litellm-import", daemon=True
            )
            _preloading.start()


def _import_quietly() -> None:
    try:
        litellm()
    except Exception:  # The first real call imports it again and reports why.
        pass


def wait_for_preload() -> None:
    """Block until :func:`preload`'s import is done (at once when none was
    started); call it off the event loop."""
    thread = _preloading
    if thread is not None:
        thread.join()


__all__ = ["litellm", "preload", "wait_for_preload"]
