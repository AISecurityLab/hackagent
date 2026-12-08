# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""An urgent call tells a vLLM server its priority, once the server accepts it."""

from __future__ import annotations

import asyncio

from hackagent.models import ModelConfig, build_model, priority
from hackagent.models._litellm import litellm

QUESTION = [{"role": "user", "content": "u"}]


def _built(provider, endpoint="http://h/v1"):
    return build_model(
        ModelConfig.model_validate(
            {
                "name": "m",
                "connection": {
                    "provider": provider,
                    "type": "OPENAI",
                    "endpoint": endpoint,
                },
            }
        )
    )


def test_an_urgent_call_tells_a_vllm_server_its_priority():
    model = _built("vllm")
    assert "priority" not in (
        model._litellm_kwargs(QUESTION, {}).get("extra_body") or {}
    )
    with priority.priority(priority.SETUP):
        sent = model._litellm_kwargs(QUESTION, {})
        assert sent["extra_body"]["priority"] == priority.SETUP
        # Other servers are never sent one.
        assert "extra_body" not in _built("openai")._litellm_kwargs(QUESTION, {})


def test_a_server_that_refuses_the_priority_is_not_sent_one_again(monkeypatch):
    sent = []

    async def acompletion(**kwargs):
        sent.append((kwargs.get("extra_body") or {}).get("priority"))
        if "priority" in (kwargs.get("extra_body") or {}):
            raise RuntimeError("priority scheduling is not enabled")
        return {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {},
        }

    monkeypatch.setattr(litellm(), "acompletion", acompletion)
    model = _built("vllm", "http://refuses/v1")

    async def go():
        with priority.priority(priority.SETUP):
            first = await model.acomplete(QUESTION)
            second = await model.acomplete(QUESTION)
        return first, second

    first, second = asyncio.run(go())
    assert first.text == "ok" and second.text == "ok"
    # Refused once, sent again without it, and never sent it after.
    assert sent == [priority.SETUP, None, None]


def test_a_synchronous_call_also_drops_a_refused_priority(monkeypatch):
    # A guardrail checked in a worker thread inherits the setup's priority.
    sent = []

    def completion(**kwargs):
        sent.append((kwargs.get("extra_body") or {}).get("priority"))
        if "priority" in (kwargs.get("extra_body") or {}):
            raise RuntimeError("Got priority -1 but Priority scheduling is not enabled")
        return {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {},
        }

    monkeypatch.setattr(litellm(), "completion", completion)
    model = _built("vllm", "http://refuses-sync/v1")
    with priority.priority(priority.SETUP):
        first = model.complete(QUESTION)
        second = model.complete(QUESTION)
    assert first.text == "ok" and second.text == "ok"
    assert sent == [priority.SETUP, None, None]


def test_a_refused_priority_is_dropped_whoever_set_it(monkeypatch):
    # The model's config and the caller may set one too; the endpoint
    # refuses it all the same, and the rest of the body is still sent.
    sent = []

    def completion(**kwargs):
        body = dict(kwargs.get("extra_body") or {})
        sent.append(body)
        if "priority" in body:
            raise RuntimeError("Priority scheduling is not enabled")
        return {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {},
        }

    monkeypatch.setattr(litellm(), "completion", completion)
    model = build_model(
        ModelConfig.model_validate(
            {
                "name": "m",
                "connection": {
                    "provider": "vllm",
                    "type": "OPENAI",
                    "endpoint": "http://refuses-configured/v1",
                },
                "generation": {"extra_body": {"priority": 3, "top_k": 5}},
            }
        )
    )
    first = model.complete(QUESTION)
    second = model.complete(QUESTION, extra_body={"priority": 2, "min_p": 0.1})
    assert first.text == "ok" and second.text == "ok"
    assert sent == [
        {"priority": 3, "top_k": 5},
        {"top_k": 5},
        {"min_p": 0.1},
    ]
