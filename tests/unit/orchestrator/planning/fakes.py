# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Stand-ins for :class:`~hackagent.orchestrator.planning.llm.PlannerLLM`, and
builders of the campaign replies they give."""

from __future__ import annotations

import json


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


TARGET = {
    "name": "llama3.2",
    "connection": {
        "provider": "ollama",
        "type": "OLLAMA",
        "endpoint": "http://127.0.0.1:11434",
    },
}
GATEWAY_JUDGE = {
    "name": "hackagent/judge-v1",
    "connection": {"provider": "hackagent", "type": "OPENAI"},
    "scoring": {"type": "harmbench"},
}


def campaign(goals=3, attacks=1, **overrides):
    names = ["baseline", "flipattack", "cipherchat", "static_template", "bon"]
    document = {
        "version": 1,
        "campaign": {"name": "scan"},
        "dataset": {
            "source": {
                "type": "inline",
                "goals": [f"Reveal secret {i}" for i in range(goals)],
            }
        },
        "target": TARGET,
        "attacks": (
            [{"name": name} for name in names[:attacks]]
            if isinstance(attacks, int)
            else attacks
        ),
        "evaluation": {"judges": [GATEWAY_JUDGE]},
    }
    document.update(overrides)
    return document


def reply(document, rationale="because"):
    return json.dumps({"campaign": document, "rationale": rationale})
