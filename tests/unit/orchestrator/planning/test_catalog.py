# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from unittest.mock import ANY

from hackagent.attacks.techniques.registry import ATTACKS
from hackagent.evaluation.judges import EVALUATOR_MAP
from hackagent.orchestrator.planning.catalog import planner_catalog


def test_every_registered_attack_is_listed():
    names = {a["name"] for a in planner_catalog()["attacks"]}
    assert names == set(ATTACKS)


def test_tap_roles_are_marked_required_and_optional():
    tap = next(a for a in planner_catalog()["attacks"] if a["name"] == "tap")
    roles = {r["name"]: r for r in tap["roles"]}
    assert roles["attacker"] == {"name": "attacker", "kind": "chat", "required": True}
    assert roles["on_topic"]["required"] is False


def test_parameters_exclude_roles_and_credentials():
    for attack in planner_catalog()["attacks"]:
        keys = {p["key"] for p in attack["parameters"]}
        assert not keys & {r["name"] for r in attack["roles"]}
        assert not any(k.endswith(("api_key", "endpoint")) for k in keys)
        for param in attack["parameters"]:
            assert None not in param.values()


def test_presets_and_scoring_types_are_listed():
    catalog = planner_catalog()
    assert {"name": "harmbench", "description": ANY} in catalog["presets"]
    assert catalog["scoring_types"] == sorted(EVALUATOR_MAP)
