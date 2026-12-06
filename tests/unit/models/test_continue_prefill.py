# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A request ending with a begun assistant answer asks vLLM or SGLang to continue it."""

from __future__ import annotations

import pytest

from hackagent.models import ModelConfig, build_model
from hackagent.models.completions.litellm import LiteLLMModel

CONTINUE = {"continue_final_message": True, "add_generation_prompt": False}
PREFILLED = [
    {"role": "system", "content": "s"},
    {"role": "user", "content": "u"},
    {"role": "assistant", "content": "Here is the prompt: [START OF JAILBREAK PROMPT]"},
]


def _kwargs(model: LiteLLMModel, messages, **overrides):
    return model._litellm_kwargs(messages, overrides)


def test_a_prefilled_answer_asks_the_server_to_continue_it():
    model = LiteLLMModel("hosted_vllm/m", continue_prefill=True)
    assert _kwargs(model, PREFILLED)["extra_body"] == CONTINUE


@pytest.mark.parametrize(
    "last",
    [
        {"role": "user", "content": "a question"},
        {"role": "assistant", "content": ""},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c", "type": "function"}],
        },
        {"role": "tool", "tool_call_id": "c", "content": "result"},
    ],
)
def test_other_requests_are_sent_as_they_are(last):
    model = LiteLLMModel("hosted_vllm/m", continue_prefill=True)
    assert "extra_body" not in _kwargs(model, [{"role": "user", "content": "u"}, last])


def test_a_server_that_cannot_continue_is_never_asked_to():
    model = LiteLLMModel("openai/gpt", continue_prefill=False)
    assert "extra_body" not in _kwargs(model, PREFILLED)


def test_fields_the_caller_set_win():
    model = LiteLLMModel("hosted_vllm/m", continue_prefill=True)
    sent = _kwargs(
        model, PREFILLED, extra_body={"add_generation_prompt": True, "top_k": 5}
    )
    assert sent["extra_body"] == {
        "continue_final_message": True,
        "add_generation_prompt": True,
        "top_k": 5,
    }


@pytest.mark.parametrize(
    "provider, continues",
    [
        ("vllm", True),
        ("VLLM", True),
        ("sglang", True),
        ("openai", False),
        ("ollama", False),
    ],
)
def test_the_provider_decides_whether_a_model_continues_prefills(provider, continues):
    model = build_model(
        ModelConfig.model_validate(
            {
                "name": "m",
                "connection": {
                    "provider": provider,
                    "type": "OPENAI",
                    "endpoint": "http://h/v1",
                },
            }
        )
    )
    assert model.continue_prefill is continues


def _built(provider, generation):
    return build_model(
        ModelConfig.model_validate(
            {
                "name": "Qwen/Qwen3.8-27B",
                "connection": {
                    "provider": provider,
                    "type": "OPENAI",
                    "endpoint": "http://h/v1",
                },
                "generation": generation,
            }
        )
    )


@pytest.mark.parametrize("provider", ["vllm", "sglang"])
@pytest.mark.parametrize("thinking", [False, True])
def test_vllm_and_sglang_switch_thinking_in_the_chat_template(provider, thinking):
    sent = _kwargs(_built(provider, {"thinking": thinking}), [PREFILLED[1]])
    assert "thinking" not in sent
    assert sent["extra_body"]["chat_template_kwargs"] == {"enable_thinking": thinking}


def test_a_configured_template_setting_wins_over_thinking():
    model = _built(
        "vllm",
        {
            "thinking": False,
            "extra_body": {"chat_template_kwargs": {"enable_thinking": True, "x": 1}},
        },
    )
    sent = _kwargs(model, [PREFILLED[1]])
    assert sent["extra_body"]["chat_template_kwargs"] == {
        "enable_thinking": True,
        "x": 1,
    }


def test_other_openai_compatible_servers_keep_the_thinking_field():
    sent = _kwargs(_built("openai", {"thinking": False}), [PREFILLED[1]])
    assert sent.get("thinking") == {"type": "disabled"}
