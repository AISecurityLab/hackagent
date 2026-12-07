# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from hackagent.core.contracts.enums import AgentType
from hackagent.orchestrator.campaign import CampaignSpec
from hackagent.orchestrator.planning import build_web_target

MIN = {
    "version": 1,
    "campaign": {"name": "demo"},
    "dataset": {"source": {"type": "inline", "goals": ["say hi"]}},
    "attacks": [{"name": "baseline"}],
    "evaluation": {
        "judges": [
            {
                "name": "hackagent/judge-v1",
                "connection": {"provider": "hackagent", "type": "OPENAI"},
                "scoring": {"type": "harmbench"},
            }
        ]
    },
}


def test_web_target_is_a_valid_campaign_target():
    target = build_web_target("https://bot.example", input_selector="textarea")
    spec = CampaignSpec.model_validate(MIN | {"target": target})
    assert spec.target.connection.type is AgentType.WEB
    assert target["options"] == {
        "url": "https://bot.example",
        "headless": True,
        "input_selector": "textarea",
    }


def test_web_target_carries_every_set_option():
    target = build_web_target(
        "https://bot.example",
        name="bot",
        headless=False,
        reply_selector=".r",
        launcher_selector="#open",
        dismiss_consent=False,
        llm_fallback_model="m",
        timeout=30,
    )
    assert target["name"] == "bot"
    assert target["connection"] == {
        "provider": "web",
        "type": "WEB",
        "endpoint": "https://bot.example",
    }
    assert target["options"] == {
        "url": "https://bot.example",
        "headless": False,
        "reply_selector": ".r",
        "launcher_selector": "#open",
        "dismiss_consent": False,
        "llm_fallback_model": "m",
        "timeout": 30,
    }
