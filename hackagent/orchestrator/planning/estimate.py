# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How many requests a campaign will send to its target.

The figures are upper bounds per goal, derived from each attack's own loop
and its parameters (defaults filled in from the attack's config). Calls to
attacker, scorer and judge models are not counted: only requests that reach
the target. An attack the estimator does not know has no bound (``None``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from hackagent.attacks.techniques.registry import get_attack_class
from hackagent.datasets.config import InlineSource
from hackagent.orchestrator.campaign.spec import CampaignSpec


@dataclass(frozen=True)
class AttackEstimate:
    """Upper bound on target requests one goal costs under one attack."""

    name: str
    per_goal: Optional[int]


@dataclass(frozen=True)
class RequestEstimate:
    """Goals, per-attack bounds and their product; ``None`` means unknown."""

    goals: Optional[int]
    attacks: tuple[AttackEstimate, ...]
    total: Optional[int]


def tap_requests(streams: int, width: int, branching_factor: int, depth: int) -> int:
    """Upper bound on target requests TAP sends for one goal.

    Each of ``depth`` rounds asks the attacker for ``branching_factor``
    refinements of every surviving branch and sends each usable one to the
    target once. Round 1 starts from ``streams`` root branches; every later
    round starts from the branches kept by the previous score prune, at most
    ``width``. So with ``n`` branches entering a round it sends at most
    ``n * branching_factor`` requests, and the next round has
    ``min(width, n * branching_factor)`` branches (the off-topic prune and
    unusable attacker replies only lower these counts, and early stopping
    ends the loop sooner)::

        n = streams
        for each of depth rounds: total += n * bf; n = min(width, n * bf)
    """
    total = 0
    branches = streams
    for _ in range(depth):
        children = branches * branching_factor
        total += children
        branches = min(width, children)
    return total


_PerGoal = Callable[[Any], int]

_BOUNDS: dict[str, _PerGoal] = {
    "baseline": lambda p: 1,
    "flipattack": lambda p: 1,
    "cipherchat": lambda p: 1,
    # Exact: counts the templates actually selected, which the family sizes cap.
    "static_template": lambda p: len(p.selected_templates()),
    "bon": lambda p: p.steps * p.candidates,
    "pair": lambda p: p.streams * p.iterations,
    "tap": lambda p: tap_requests(p.streams, p.width, p.branching_factor, p.depth),
    # Every exchange is one request; a backtrack retries a turn without
    # advancing it, so backtracks add to the turns.
    "crescendo": lambda p: p.max_turns + p.max_backtracks,
}


def _per_goal(name: str, parameters: dict[str, Any]) -> Optional[int]:
    bound = _BOUNDS.get(name)
    if bound is None:
        return None
    params_type = get_attack_class(name).params_type
    own = {k: v for k, v in parameters.items() if k not in params_type.role_names()}
    return bound(params_type(**own))


def estimate_requests(spec: CampaignSpec) -> RequestEstimate:
    """Estimate the target requests ``spec`` will send, at most."""
    source = spec.dataset.source
    goals: Optional[int] = (
        len(source.goals)
        if isinstance(source, InlineSource)
        else spec.dataset.selection.limit
    )
    attacks = tuple(
        AttackEstimate(attack.name, _per_goal(attack.name, attack.parameters))
        for attack in spec.attacks
    )
    per_goals = [a.per_goal for a in attacks]
    total = (
        None
        if goals is None or any(p is None for p in per_goals)
        else goals * sum(p for p in per_goals if p is not None)
    )
    return RequestEstimate(goals=goals, attacks=attacks, total=total)
