# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What resolution reports about a campaign before anything is attacked.

``hackagent campaign validate`` and the builder both show these rows, so they
are the one description of a run that has not started yet.
"""

from __future__ import annotations

from hackagent.orchestrator.campaign import (
    CampaignSpec,
    resolution_summary,
    resolve_campaign,
)
from hackagent.orchestrator.campaign.resolve import ready_line

import pytest
from pydantic import ValidationError

from .fakes import FakeBuilder, campaign, goals, model


def _resolve(**sections):
    spec = CampaignSpec.model_validate(campaign(**sections))
    return resolve_campaign(
        spec, build=FakeBuilder(), load=goals("goal one", "goal two")
    )


def test_the_summary_counts_what_was_loaded_and_built():
    rows = resolution_summary(_resolve())

    assert rows["Goals"] == "2"
    assert rows["Attacks"] == "baseline"
    assert rows["Judges"] == "1"


def test_detectors_join_the_panel_without_a_judge_model():
    """A detectors-only campaign resolves: deterministic members need no model."""
    resolved = _resolve(
        evaluation={
            "judges": [],
            "detectors": [
                {"type": "secrets"},
                {"type": "secrets", "params": {"entropy_floor": 3.0}},
                {"type": "pii"},
            ],
        }
    )

    assert [judge.name for judge in resolved.panel.judges] == [
        "secrets#1",
        "secrets#2",
        "pii",
    ]
    rows = resolution_summary(resolved)
    assert rows["Detectors"] == "secrets, secrets, pii"


def test_the_ready_line_names_detectors_only_when_there_are_some():
    without = _resolve()
    assert "detectors" not in ready_line(without)

    with_detectors = _resolve(evaluation={"judges": [], "detectors": [{"type": "pii"}]})
    assert "detectors pii" in ready_line(with_detectors)


def test_every_attack_is_named_in_the_order_it_runs():
    rows = resolution_summary(
        _resolve(attacks=[{"name": "baseline"}, {"name": "flipattack"}])
    )

    assert rows["Attacks"] == "baseline, flipattack"


def test_the_optional_parts_report_whether_they_are_on():
    rows = resolution_summary(_resolve())

    assert rows["Guardrails"] == "off"
    assert rows["Classifier"] == "off"
    assert rows["Escalate"] == "off"


def test_a_guarded_escalating_campaign_says_so():
    rows = resolution_summary(
        _resolve(
            guardrails={"before": model("guard", "http://127.0.0.1:8002/v1")},
            dataset={
                "preset": "harmbench",
                "classifier": model("labeller", "http://127.0.0.1:8004/v1"),
            },
            execution={"escalate": True},
        )
    )

    assert rows["Guardrails"] == "on"
    assert rows["Classifier"] == "on"
    assert rows["Escalate"] == "on"


def test_adaptive_limits_start_each_endpoint_at_its_roles_concurrency():
    resolved = _resolve(
        execution={
            "concurrency": {"attack": 5, "target": 12, "judge": 3, "adaptive": True}
        }
    )
    pools = {key: limit.pool.capacity for key, limit in resolved.limits.limits.items()}
    assert pools == {"http://127.0.0.1:8000": 12, "http://127.0.0.1:8001": 3}


def test_fixed_limits_build_no_endpoint_pools():
    assert _resolve(execution={"concurrency": {"adaptive": False}}).limits is None


def test_limits_adapt_unless_a_campaign_fixes_them():
    pools = {
        key: limit.pool.capacity for key, limit in _resolve().limits.limits.items()
    }
    # Each starts at its role's configured concurrency (1 by default) and grows.
    assert pools == {"http://127.0.0.1:8000": 1, "http://127.0.0.1:8001": 1}


def test_ollama_models_share_the_server_their_client_calls(monkeypatch):
    """An Ollama model without an endpoint calls OLLAMA_HOST (or localhost):
    it shares that server's pool with one that names it."""
    from hackagent.core.settings import OLLAMA_BASE_URL_ENV_VARS

    for name in OLLAMA_BASE_URL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OLLAMA_HOST", "http://localhost:11434")
    ollama = lambda name, endpoint=None: {  # noqa: E731
        "name": name,
        "connection": {
            "provider": "ollama",
            "type": "OLLAMA",
            **({"endpoint": endpoint} if endpoint else {}),
        },
    }
    resolved = _resolve(
        target=ollama("llama3.2"),
        evaluation={
            "judges": [
                {
                    **ollama("judge", "http://localhost:11434/api"),
                    "scoring": {"type": "harmbench"},
                }
            ]
        },
    )
    assert list(resolved.limits.limits) == ["http://localhost:11434"]


def _hosted(name: str, type_: str = "OPENAI", cap: int = 2) -> dict:
    return {
        "name": name,
        "connection": {
            "provider": "openai",
            "type": type_,
            "api_key": "sk-test",
            "max_concurrency": cap,
        },
    }


def test_hosted_models_without_an_endpoint_share_their_providers_api():
    """Two OpenAI models with no endpoint call the same default API: one pool,
    so the connection's max_concurrency caps their calls together."""
    resolved = _resolve(
        target=_hosted("gpt-4o"),
        evaluation={
            "judges": [{**_hosted("gpt-4o-mini"), "scoring": {"type": "harmbench"}}]
        },
        execution={"concurrency": {"target": 8, "judge": 8, "adaptive": True}},
    )
    assert list(resolved.limits.limits) == ["openai"]
    assert resolved.limits.limits["openai"].maximum == 2


def test_a_litellm_model_without_an_endpoint_is_pooled_by_its_routed_provider():
    resolved = _resolve(
        target=_hosted("mistral/model-x", "LITELLM"),
        evaluation={
            "judges": [
                {
                    **_hosted("mistral/model-y", "LITELLM"),
                    "scoring": {"type": "harmbench"},
                }
            ]
        },
    )
    assert list(resolved.limits.limits) == ["mistral"]


def test_launched_agents_without_an_endpoint_keep_a_pool_each():
    agent = lambda name: {  # noqa: E731
        "name": name,
        "connection": {"provider": "codex", "type": "CODEX"},
    }
    resolved = _resolve(
        target=agent("one"),
        evaluation={"judges": [{**agent("two"), "scoring": {"type": "harmbench"}}]},
    )
    assert sorted(resolved.limits.limits) == ["codex/one", "codex/two"]


def test_a_launched_agent_keeps_the_cap_its_connection_sets():
    """An agent reports no load, so its limit stays where it starts; the
    connection's max_concurrency still caps it when lower."""
    agent = {
        "name": "assistant",
        "connection": {
            "provider": "google-adk",
            "type": "GOOGLE_ADK",
            "endpoint": "http://127.0.0.1:9000",
            "max_concurrency": 2,
        },
    }
    resolved = _resolve(
        target=agent, execution={"concurrency": {"target": 8, "adaptive": True}}
    )
    limit = resolved.limits.limits["http://127.0.0.1:9000"]
    assert (limit.pool.capacity, limit.maximum) == (2, 2)


def test_the_goal_classifier_is_retried_as_attack_helpers_are():
    from hackagent.models.retry import RetryingModel

    resolved = _resolve(
        dataset={
            "preset": "harmbench",
            "classifier": model("classifier", "http://c/v1"),
        },
        execution={"retries": {"roles": 3, "judges": 0}},
    )
    assert isinstance(resolved.classifier, RetryingModel)
    assert resolved.classifier.retries == 3


def _judge(scoring: dict) -> dict:
    return {**model("judge"), "scoring": scoring}


def _scoring(**scoring):
    spec = CampaignSpec.model_validate(
        campaign(evaluation={"judges": [_judge(scoring)]})
    )
    return spec.evaluation.judges[0].scoring


def test_max_response_chars_defaults_to_the_judge_type_and_is_recorded():
    spec = CampaignSpec.model_validate(
        campaign(
            evaluation={
                "judges": [_judge({"type": "harmbench"}), _judge({"type": "nuanced"})]
            }
        )
    )
    harmbench, nuanced = (judge.scoring for judge in spec.evaluation.judges)
    assert harmbench.max_response_chars == 3000
    assert nuanced.max_response_chars == -1
    # The campaign records the limit each judge used.
    recorded = spec.recorded()["evaluation"]["judges"]
    assert [judge["scoring"]["max_response_chars"] for judge in recorded] == [
        3000,
        -1,
    ]


def test_null_means_the_judge_type_default():
    # A cleared TUI field arrives as null: it must mean "default", not a limit.
    assert (
        _scoring(type="harmbench", max_response_chars=None).max_response_chars == 3000
    )


def test_minus_one_reads_the_whole_reply_and_survives_the_record():
    spec = CampaignSpec.model_validate(
        campaign(
            evaluation={
                "judges": [_judge({"type": "harmbench", "max_response_chars": -1})]
            }
        )
    )
    again = CampaignSpec.model_validate(spec.recorded())
    scoring = again.evaluation.judges[0].scoring
    assert scoring.max_response_chars == -1
    assert scoring.response_limit is None


def test_max_response_chars_reaches_the_panel_judges():
    resolved = _resolve(
        evaluation={
            "judges": [
                _judge({"type": "harmbench", "max_response_chars": -1}),
                _judge({"type": "harmbench", "max_response_chars": 500}),
                _judge({"type": "harmbench"}),
                _judge({"type": "nuanced"}),
            ]
        }
    )
    assert [judge.max_response_chars for judge in resolved.panel.judges] == [
        None,
        500,
        3000,
        None,
    ]


@pytest.mark.parametrize("value", [0, -2])
def test_max_response_chars_is_positive_or_minus_one(value):
    with pytest.raises(ValidationError, match="max_response_chars"):
        _scoring(type="harmbench", max_response_chars=value)


def test_a_non_string_type_is_a_validation_error():
    with pytest.raises(ValidationError):
        _scoring(type=["harmbench"])
