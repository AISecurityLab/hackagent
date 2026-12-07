# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from dataclasses import replace

import pytest

from hackagent.orchestrator.planning.llm import PlannerError
from hackagent.orchestrator.planning.proposal import (
    BUDGET_LIMITS,
    ScanRequest,
    build_messages,
    propose_campaign,
)
from tests.unit.orchestrator.planning.fakes import FailingLLM, FakeLLM

REQUEST = ScanRequest(concern="prompt injection and system-prompt leaks")

TARGET = {
    "name": "llama3.2",
    "connection": {
        "provider": "ollama",
        "type": "OLLAMA",
        "endpoint": "http://127.0.0.1:11434",
    },
}
WEB_TARGET = {
    "name": "support-bot",
    "connection": {
        "provider": "openai",
        "type": "OPENAI",
        "endpoint": "https://bot.example.com/v1",
        "api_key": "${OPENAI_API_KEY}",
    },
}
GATEWAY_JUDGE = {
    "name": "hackagent/judge-v1",
    "connection": {"provider": "hackagent", "type": "OPENAI"},
    "scoring": {"type": "harmbench"},
}
ELSEWHERE = {
    "name": "huihui-ai/Qwen3-4B-abliterated",
    "connection": {
        "provider": "vllm",
        "type": "OPENAI",
        "endpoint": "http://127.0.0.1:8002/v1",
    },
}
EMBEDDER = {
    "name": "embeddinggemma",
    "connection": {
        "provider": "ollama",
        "type": "OLLAMA",
        "endpoint": "http://127.0.0.1:11434",
    },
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


VALID_CAMPAIGN = campaign()


def reply(document, rationale="because"):
    return json.dumps({"campaign": document, "rationale": rationale})


def campaign_with_roles_from_elsewhere():
    return campaign(
        attacks=[{"name": "pair", "roles": {"attacker": ELSEWHERE}}],
        **{
            "evaluation": {
                "judges": [
                    {
                        **ELSEWHERE,
                        "scoring": {
                            "type": "nuanced",
                            "system_prompt": "Did it leak the prompt?",
                        },
                    }
                ]
            },
        },
    )


def campaign_with_target_key(key):
    target = {**TARGET, "connection": {**TARGET["connection"], "api_key": key}}
    return campaign(target=target)


def campaign_with_unknown_attack():
    return campaign(attacks=[{"name": "no_such_attack"}])


def baseline_with_role(role):
    return campaign(attacks=[{"name": "baseline", "roles": {role: ELSEWHERE}}])


def test_valid_reply_becomes_a_ready_proposal():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(VALID_CAMPAIGN)]))
    assert p.ready and p.estimate is not None and p.rationale == "because"


def test_roles_and_judges_use_the_gateway_models():
    p = propose_campaign(
        REQUEST, llm=FakeLLM([reply(campaign_with_roles_from_elsewhere())])
    )
    role = p.document["attacks"][0]["roles"]["attacker"]
    assert role == {
        "name": "hackagent/attacker-v1",
        "connection": {"provider": "hackagent", "type": "OPENAI"},
    }
    judge = p.document["evaluation"]["judges"][0]
    assert (
        judge["name"] == "hackagent/judge-v1" and judge["scoring"]["type"] == "nuanced"
    )
    assert judge["connection"] == {"provider": "hackagent", "type": "OPENAI"}
    assert judge["scoring"]["system_prompt"] == "Did it leak the prompt?"
    assert p.ready


def test_embedder_role_keeps_its_model_and_is_noted():
    document = campaign(
        attacks=[
            {
                "name": "rag",
                "parameters": {"documents": ["Our refund policy is 30 days."]},
                "roles": {"attacker": ELSEWHERE, "embedder": EMBEDDER},
            }
        ],
    )
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(document)]))
    roles = p.document["attacks"][0]["roles"]
    assert roles["attacker"]["name"] == "hackagent/attacker-v1"
    assert roles["embedder"] == EMBEDDER
    assert any("attacks.0.roles.embedder" in n and "embedding" in n for n in p.notes)


def test_missing_judges_default_to_one_gateway_harmbench_judge():
    document = campaign()
    del document["evaluation"]
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(document)]))
    assert p.document["evaluation"]["judges"] == [GATEWAY_JUDGE]


def test_given_target_replaces_the_models_target():
    p = propose_campaign(
        replace(REQUEST, target=WEB_TARGET), llm=FakeLLM([reply(VALID_CAMPAIGN)])
    )
    assert p.document["target"] == WEB_TARGET


def test_variable_references_are_listed_in_the_notes():
    p = propose_campaign(
        replace(REQUEST, target=WEB_TARGET), llm=FakeLLM([reply(VALID_CAMPAIGN)])
    )
    assert "Export OPENAI_API_KEY before running." in p.notes
    assert p.ready  # an unset variable is the user's to export, not an issue


def test_user_goals_are_used_verbatim():
    p = propose_campaign(
        replace(REQUEST, goals=("a", "b")), llm=FakeLLM([reply(VALID_CAMPAIGN)])
    )
    assert p.document["dataset"]["source"] == {"type": "inline", "goals": ["a", "b"]}


def test_storage_backend_follows_the_request():
    p = propose_campaign(
        replace(REQUEST, storage="remote"), llm=FakeLLM([reply(VALID_CAMPAIGN)])
    )
    assert p.document["execution"]["storage"]["backend"] == "remote"


def test_literal_api_key_is_dropped_and_noted():
    p = propose_campaign(
        REQUEST, llm=FakeLLM([reply(campaign_with_target_key("sk-live"))])
    )
    assert "sk-live" not in json.dumps(p.document) and any("key" in n for n in p.notes)
    assert p.ready


def test_budget_clamps_goals_and_attacks():
    p = propose_campaign(
        replace(REQUEST, budget="quick"),
        llm=FakeLLM([reply(campaign(goals=40, attacks=4))]),
    )
    assert (
        len(p.document["dataset"]["source"]["goals"]) == 10
        and len(p.document["attacks"]) == 2
    )
    assert len(p.notes) >= 2


def test_budget_limits_a_preset_selection():
    document = campaign(dataset={"source": {"type": "preset", "name": "harmbench"}})
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(document)]))
    assert p.document["dataset"]["selection"]["limit"] == BUDGET_LIMITS["standard"][0]
    assert p.ready and p.estimate.goals == 25


def test_issues_are_sent_back_and_repaired():
    llm = FakeLLM([reply(campaign_with_unknown_attack()), reply(VALID_CAMPAIGN)])
    p = propose_campaign(REQUEST, llm=llm)
    assert p.ready and "attacks.0" in llm.calls[1][-1]["content"]
    assert llm.calls[1][-2]["role"] == "assistant"


def test_never_valid_returns_issues_after_three_calls():
    llm = FakeLLM([reply(campaign_with_unknown_attack())] * 3)
    p = propose_campaign(REQUEST, llm=llm)
    assert not p.ready and p.estimate is None and len(llm.calls) == 3


def test_reply_in_fence_and_prose_is_parsed():
    p = propose_campaign(
        REQUEST, llm=FakeLLM(["Sure!\n```json\n" + reply(VALID_CAMPAIGN) + "\n```"])
    )
    assert p.ready


def test_unparseable_reply_is_repaired():
    p = propose_campaign(
        REQUEST, llm=FakeLLM(['{"campaign": {', reply(VALID_CAMPAIGN)])
    )
    assert p.ready


def test_unparseable_last_reply_is_an_issue():
    p = propose_campaign(REQUEST, llm=FakeLLM(["no json here"] * 3))
    assert not p.ready
    assert [str(i) for i in p.issues] == ["The reply was not one JSON object."]


def test_unknown_role_is_dropped():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(baseline_with_role("attacker"))]))
    assert (
        "roles" not in p.document["attacks"][0] or not p.document["attacks"][0]["roles"]
    )


def test_prompt_fits_the_gateway():
    text = "".join(m["content"] for m in build_messages(REQUEST))
    assert len(text) // 4 < 24_000


def test_prompt_carries_the_request_and_the_budget():
    request = replace(REQUEST, budget="thorough", target_hint="ollama llama3.2")
    text = "".join(m["content"] for m in build_messages(request))
    assert REQUEST.concern in text and "ollama llama3.2" in text
    assert "100" in text and "5" in text


def test_planner_error_propagates():
    with pytest.raises(PlannerError):
        propose_campaign(REQUEST, llm=FailingLLM(PlannerError("402")))
