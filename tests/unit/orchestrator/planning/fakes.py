# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Stand-ins for :class:`~hackagent.orchestrator.planning.llm.PlannerLLM`."""

from __future__ import annotations


class FakeLLM:
    """Answers with ``replies`` in order; records the messages of each call."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]]) -> str:
        self.calls.append([dict(message) for message in messages])
        return self._replies.pop(0)


class FailingLLM:
    """Raises ``exc`` on every call."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]]) -> str:
        self.calls.append([dict(message) for message in messages])
        raise self._exc
