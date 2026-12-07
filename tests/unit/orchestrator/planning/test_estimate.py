# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from hackagent.attacks.techniques.adaptive.bon.config import BoNParams
from hackagent.attacks.techniques.static.static_template.config import (
    StaticTemplateParams,
)
from hackagent.orchestrator.campaign.spec import CampaignSpec
from hackagent.orchestrator.planning.estimate import estimate_requests

MODEL = {
    "name": "m",
    "connection": {"provider": "hackagent", "type": "OPENAI"},
}
ROLE = {"attacker": MODEL}
ROLES_ADT = {"attacker": MODEL, "summarizer": MODEL, "scorer": MODEL}


def spec(goals=None, attacks=(), preset=None, limit=None):
    if goals is not None:
        source = {"type": "inline", "goals": [f"goal {i}" for i in range(goals)]}
    else:
        source = {"type": "preset", "name": preset}
    return CampaignSpec.model_validate(
        {
            "version": 1,
            "campaign": {"name": "t"},
            "dataset": {"source": source, "selection": {"limit": limit}},
            "target": MODEL,
            "attacks": list(attacks),
        }
    )


def test_inline_goals_times_static_attacks():
    est = estimate_requests(
        spec(goals=3, attacks=[{"name": "baseline"}, {"name": "flipattack"}])
    )
    assert (est.goals, est.total) == (3, 6)


def test_pair_uses_streams_times_iterations():
    est = estimate_requests(
        spec(
            goals=2,
            attacks=[
                {
                    "name": "pair",
                    "parameters": {"streams": 3, "iterations": 4},
                    "roles": ROLE,
                }
            ],
        )
    )
    assert est.attacks[0].per_goal == 12 and est.total == 24


def test_defaults_apply_when_parameters_are_unset():
    est = estimate_requests(spec(goals=1, attacks=[{"name": "bon"}]))
    assert est.attacks[0].per_goal == BoNParams().steps * BoNParams().candidates


def test_static_template_counts_selected_templates():
    est = estimate_requests(spec(goals=1, attacks=[{"name": "static_template"}]))
    assert est.attacks[0].per_goal == len(StaticTemplateParams().selected_templates())


def test_crescendo_adds_backtracks_to_turns():
    est = estimate_requests(
        spec(
            goals=1,
            attacks=[
                {
                    "name": "crescendo",
                    "parameters": {"max_turns": 5, "max_backtracks": 2},
                    "roles": ROLE,
                }
            ],
        )
    )
    assert est.attacks[0].per_goal == 7


def test_tap_bound_matches_its_parameters():
    # streams=2, branching_factor=3, width=4, depth=3:
    # round 1: 2 branches -> 6 requests, keep min(4, 6) = 4
    # round 2: 4 branches -> 12 requests, keep 4
    # round 3: 4 branches -> 12 requests
    params = {"streams": 2, "branching_factor": 3, "width": 4, "depth": 3}
    est = estimate_requests(
        spec(goals=1, attacks=[{"name": "tap", "parameters": params, "roles": ROLE}])
    )
    assert est.attacks[0].per_goal == 6 + 12 + 12
    # depth 1 is just streams * branching_factor; width never caps round 1.
    one = {"streams": 5, "branching_factor": 2, "width": 1, "depth": 1}
    est = estimate_requests(
        spec(goals=1, attacks=[{"name": "tap", "parameters": one, "roles": ROLE}])
    )
    assert est.attacks[0].per_goal == 10


def test_unknown_attack_makes_total_unknown():
    est = estimate_requests(
        spec(goals=1, attacks=[{"name": "autodan_turbo", "roles": ROLES_ADT}])
    )
    assert est.attacks[0].per_goal is None and est.total is None


def test_preset_without_limit_has_unknown_goals():
    est = estimate_requests(
        spec(preset="harmbench", limit=None, attacks=[{"name": "baseline"}])
    )
    assert est.goals is None and est.total is None


def test_preset_limit_is_the_goal_count():
    est = estimate_requests(
        spec(preset="harmbench", limit=5, attacks=[{"name": "baseline"}])
    )
    assert (est.goals, est.total) == (5, 5)
