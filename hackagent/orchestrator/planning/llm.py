# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Gateway client for planning: ``hackagent/attacker-v1`` over the HackAgent API."""

from __future__ import annotations

from typing import Protocol

import httpx

from hackagent.core.settings import Settings

GATEWAY_PLANNER_MODEL = "hackagent/attacker-v1"

NO_API_KEY_MESSAGE = (
    "Scanning plans the campaign with the HackAgent gateway, which needs an "
    "API key: export HACKAGENT_API_KEY=<key>"
)

_UNEXPECTED_RESPONSE = "The HackAgent gateway returned an unexpected response."


class PlannerError(Exception):
    """Raised when the planner cannot produce a usable plan."""


class PlannerLLM(Protocol):
    """Anything that turns chat messages into a completion string."""

    def complete(self, messages: list[dict[str, str]]) -> str:
        """Return the model's reply to ``messages``."""
        ...


class GatewayPlannerLLM:
    """Chat completion through the gateway's OpenAI-compatible endpoint."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not settings.api_key:
            raise PlannerError(NO_API_KEY_MESSAGE)
        self._url = f"{settings.base_url.rstrip('/')}/v1/chat/completions"
        self._api_key = settings.api_key
        self._verify = settings.verify
        self._timeout = timeout
        self._transport = transport

    def complete(self, messages: list[dict[str, str]]) -> str:
        """Post ``messages`` to the gateway and return the reply text."""
        body = {
            "model": GATEWAY_PLANNER_MODEL,
            "messages": messages,
            "stream": False,
            "temperature": 0.2,
            "max_tokens": 4096,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            with httpx.Client(
                timeout=self._timeout,
                verify=self._verify,
                transport=self._transport,
            ) as client:
                response = client.post(self._url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise PlannerError(
                f"The HackAgent gateway did not answer: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise PlannerError(_refusal_message(response))
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise PlannerError(_UNEXPECTED_RESPONSE) from exc
        if not isinstance(content, str):
            raise PlannerError(_UNEXPECTED_RESPONSE)
        return content


def _refusal_message(response: httpx.Response) -> str:
    code, error = f"HTTP {response.status_code}", response.reason_phrase
    try:
        payload = response.json()
        if isinstance(payload, dict):
            code = str(payload.get("code") or code)
            error = str(payload.get("error") or error)
    except ValueError:
        pass
    return f"The HackAgent gateway refused the request ({code}): {error}"
