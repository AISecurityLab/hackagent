# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json

import httpx
import pytest

from hackagent.core.settings import Settings
from hackagent.orchestrator.planning.llm import GatewayPlannerLLM, PlannerError


@pytest.fixture
def settings(tmp_path):
    def build(api_key="k", base_url="https://api.test"):
        return Settings.resolve(
            api_key=api_key,
            base_url=base_url,
            env={},
            config_path=tmp_path / "config.json",
        )

    return build


@pytest.fixture
def gateway_with(settings):
    def build(handler):
        return GatewayPlannerLLM(settings(), transport=httpx.MockTransport(handler))

    return build


def test_posts_to_the_gateway_and_returns_content(settings):
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    llm = GatewayPlannerLLM(
        settings(api_key="k", base_url="https://api.test"),
        transport=httpx.MockTransport(handler),
    )
    assert llm.complete([{"role": "user", "content": "hi"}]) == "{}"
    assert seen["url"] == "https://api.test/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"] | {"messages": None} == {
        "model": "hackagent/attacker-v1",
        "messages": None,
        "stream": False,
        "temperature": 0.2,
        "max_tokens": 4096,
    }


def test_no_api_key_says_how_to_set_one(settings):
    with pytest.raises(PlannerError, match="export HACKAGENT_API_KEY=<key>"):
        GatewayPlannerLLM(settings(api_key=None))


@pytest.mark.parametrize(
    "status,code", [(402, "INSUFFICIENT_CREDITS"), (400, "INPUT_TOO_LARGE")]
)
def test_gateway_refusal_names_its_code(gateway_with, status, code):
    llm = gateway_with(
        lambda r: httpx.Response(status, json={"error": "nope", "code": code})
    )
    with pytest.raises(PlannerError, match=code):
        llm.complete([{"role": "user", "content": "x"}])


def test_timeout_is_a_planner_error(gateway_with):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(PlannerError, match="did not answer"):
        gateway_with(handler).complete([{"role": "user", "content": "x"}])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    ],
    ids=["non-json", "missing-choices", "null-content"],
)
def test_malformed_success_body_is_a_planner_error(gateway_with, response):
    with pytest.raises(PlannerError, match="unexpected response"):
        gateway_with(lambda r: response).complete([{"role": "user", "content": "x"}])


def test_non_json_refusal_names_the_status(gateway_with):
    llm = gateway_with(lambda r: httpx.Response(502, text="Bad Gateway"))
    with pytest.raises(PlannerError, match="HTTP 502"):
        llm.complete([{"role": "user", "content": "x"}])
