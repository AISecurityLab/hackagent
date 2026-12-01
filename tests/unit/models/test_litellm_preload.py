# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""LiteLLM can be imported ahead of the first model call, off the event loop."""

from __future__ import annotations


def test_litellm_preload_imports_it_once():
    import sys

    from hackagent.models import _litellm

    _litellm.preload()
    _litellm.preload()
    _litellm.wait_for_preload()
    assert "litellm" in sys.modules
    assert sys.modules["litellm"].suppress_debug_info is True
