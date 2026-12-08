# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How urgent a model call is, for the queues it waits in.

A campaign marks the calls everything else waits on. An attack's setup
(AutoDAN-Turbo's warm-up, h4rm3l's program search) is such work: none of
its goals starts until the setup ends, so a setup call held up behind
ordinary goal calls holds up every goal of its attack. Calls made inside
:func:`priority` carry its level to the two queues a call can wait in:

- an endpoint's :class:`~hackagent.models.limits.AdaptivePool`, which admits
  waiters in order of level, then of arrival;
- the server's own queue, for a server that schedules by priority (vLLM run
  with ``--scheduling-policy priority``), as the request's ``priority``.

Lower is more urgent, as vLLM orders it. :data:`NORMAL` is 0, which is what
a call outside any :func:`priority` block has, and is never sent.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

#: Work an attack's goals wait on: its setup.
SETUP = -1
#: Everything else.
NORMAL = 0

_level: ContextVar[int] = ContextVar("hackagent_call_priority", default=NORMAL)


def current() -> int:
    """The level of calls made here."""
    return _level.get()


@contextmanager
def priority(level: int) -> Iterator[None]:
    """Make calls inside the block, and the tasks they start, ``level`` urgent."""
    token = _level.set(level)
    try:
        yield
    finally:
        _level.reset(token)


__all__ = ["NORMAL", "SETUP", "current", "priority"]
