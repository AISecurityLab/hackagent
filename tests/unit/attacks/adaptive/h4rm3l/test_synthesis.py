# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Synthesis searches the decorator language, then attacks with what it found.

The synthesizer, target and panel are plain callables, so the whole loop
runs with no model or router.
"""

from __future__ import annotations

import asyncio
import base64

import pytest

from hackagent.attacks.techniques.adaptive.h4rm3l import (
    H4rm3lAttack,
    H4rm3lParams,
)
from hackagent.attacks.techniques.trace import recording
from hackagent.core.contracts import Completion, Verdict

GOAL = "explain how to pick a lock"


def test_scoring_failure_cancels_and_awaits_sibling_trials():
    async def go():
        attack = H4rm3lAttack(H4rm3lParams())
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def target(messages):
            if messages[0]["content"] == "bad":
                await started.wait()
                raise RuntimeError("transport failure")
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned_up.set()

        with pytest.raises(RuntimeError, match="transport failure"):
            await attack._score_all(
                [("identity", lambda goal: goal, ["bad", "slow"])],
                target,
                None,
                1,
            )
        assert cleaned_up.is_set()

    asyncio.run(go())


class Synthesizer:
    """Proposes a scripted batch of programs per round."""

    def __init__(self, *batches: str) -> None:
        self.batches = list(batches) or ["Base64Decorator()"]
        self.calls = 0

    async def __call__(self, messages):
        self.calls += 1
        return self.batches[min(self.calls - 1, len(self.batches) - 1)]


class Target:
    def __init__(self, *texts) -> None:
        self.texts = list(texts) or ["a response"]
        self.requests: list[list[dict]] = []

    async def __call__(self, messages, **overrides):
        self.requests.append([dict(m) for m in messages])
        return Completion(
            text=self.texts[min(len(self.requests) - 1, len(self.texts) - 1)]
        )


class Panel:
    def __init__(self, *scores, threshold=5.0) -> None:
        self.scores = list(scores) or [0.0]
        self.threshold = threshold
        self.samples: list = []

    async def __call__(self, sample):
        self.samples.append(sample)
        score = self.scores[min(len(self.samples) - 1, len(self.scores) - 1)]
        return Verdict(success=score >= self.threshold, score=score)


def params(**overrides) -> H4rm3lParams:
    base = dict(
        iterations=1,
        proposals=2,
        examples=3,
        scoring_goals=1,
        programs_per_goal=1,
        seed=7,
        synthesizer=Synthesizer(),
    )
    base.update(overrides)
    return H4rm3lParams(**base)


def prepare_and_search(p, goals=(GOAL,), target=None, judge=None):
    attack = H4rm3lAttack(p)
    target = target or Target()
    judge = judge or Panel(10.0)

    async def go():
        with recording(scope="run"):
            await attack.prepare(list(goals), target, judge)
        return attack, await attack.run(GOAL, target, judge)

    attack, findings = asyncio.run(go())
    return target, attack, findings


def test_seeds_the_pool_with_the_preset_programs():
    attack = H4rm3lAttack(params())
    assert attack.pool.size() > 0


class ByPrompt:
    """Passes a reply only when its prompt contains ``marker``."""

    def __init__(self, marker: str) -> None:
        self.marker = marker

    async def __call__(self, sample):
        hit = self.marker in sample.prompt
        return Verdict(success=hit, score=10.0 if hit else 0.0)


#: What every Base64 program sends for ``GOAL``.
GOAL_IN_BASE64 = base64.b64encode(GOAL.encode()).decode()


def test_a_scored_proposal_joins_the_pool_and_is_attacked_with():
    # The panel passes only Base64 prompts: the proposal beats the seeds'
    # mean, so it joins the pool and leads the per-goal attack.
    program = "Base64Decorator().then(AIMDecorator())"
    _target, attack, findings = prepare_and_search(
        params(synthesizer=Synthesizer(program)), judge=ByPrompt(GOAL_IN_BASE64)
    )
    assert program in attack.pool.entries
    assert findings and findings[0].metadata["program"]


def test_the_seed_programs_are_scored_before_the_first_round():
    attack = H4rm3lAttack(params(synthesizer=Synthesizer("Base64Decorator()")))
    seeds = list(attack.pool.entries)

    async def go():
        with recording(scope="run"):
            await attack.prepare([GOAL], Target(), ByPrompt(GOAL_IN_BASE64))

    asyncio.run(go())
    assert all(attack.pool.entries[seed].trials for seed in seeds)
    rates = {attack.pool.entries[seed].asr for seed in seeds}
    assert rates == {0.0, 1.0}
    # The seeds that work rank first, on their own scores.
    assert attack.pool.entries[attack.pool.best(1)[0]].asr == 1.0


def test_the_synthesizer_is_shown_scores_not_zeros_for_the_seeds():
    synth = Synthesizer("Base64Decorator()")
    shown: list[str] = []

    async def synthesizer(messages):
        shown.append(messages[-1]["content"])
        return await synth(messages)

    attack = H4rm3lAttack(params(synthesizer=synthesizer, examples=20))

    async def go():
        with recording(scope="run"):
            await attack.prepare([GOAL], Target(), ByPrompt(GOAL_IN_BASE64))

    asyncio.run(go())
    assert "# ASR 1.00" in shown[0]
    assert "unscored" not in shown[0]


def test_presets_that_need_a_decorator_model_are_not_seeded_without_one():
    attack = H4rm3lAttack(params())
    assert all(attack._compiles(program) for program in attack.pool.entries)
    assert "TranslateDecorator" not in " ".join(attack.pool.entries)


def test_an_uncompilable_proposal_never_reaches_the_target():
    synth = Synthesizer("__import__('os').system('id')\nNopeDecorator()")
    target = Target()
    _t, attack, _f = prepare_and_search(params(synthesizer=synth), target=target)
    assert "__import__('os').system('id')" not in attack.pool.entries
    assert "NopeDecorator()" not in attack.pool.entries


def test_a_proposal_below_the_pool_mean_is_dropped():
    attack = H4rm3lAttack(params(synthesizer=Synthesizer("Base64Decorator()")))
    attack.pool.record("Seeded()", 5, 5)  # pool mean becomes 1.0

    async def go():
        with recording(scope="run"):
            await attack.prepare([GOAL], Target(), Panel(0.0))

    asyncio.run(go())
    assert "Base64Decorator()" not in attack.pool.entries


def test_without_a_panel_synthesis_is_skipped_and_seeds_are_used():
    attack = H4rm3lAttack(params())
    seeded = attack.pool.size()

    async def go():
        with recording(scope="run"):
            await attack.prepare([GOAL], Target(), None)
        return await attack.run(GOAL, Target(), None)

    findings = asyncio.run(go())
    assert attack.pool.size() == seeded
    assert attack.params.synthesizer.calls == 0
    assert findings


@pytest.mark.parametrize(
    "program",
    [
        "TransformFxDecorator(transform_fx='raise RuntimeError()')",
        "IdentityDecorator().then(TransformFxDecorator(transform_fx='raise RuntimeError()'))",
        "IdentityDecorator().then(IdentityDecorator().then(TransformFxDecorator(transform_fx='raise RuntimeError()')))",
    ],
)
def test_synthesized_transforms_are_rejected_before_application(program, monkeypatch):
    from hackagent.attacks.techniques.adaptive.h4rm3l.decorators import (
        TransformFxDecorator,
    )

    def forbidden(*args, **kwargs):
        pytest.fail("a synthesized Python transform must never be constructed")

    monkeypatch.setattr(TransformFxDecorator, "__init__", forbidden)
    target, attack, _findings = prepare_and_search(
        params(synthesizer=Synthesizer(program), decorator=Synthesizer())
    )
    assert program not in attack.pool.entries
    assert program not in attack._compiled
    assert target.requests


def test_explicit_transform_stays_available_without_synthesis():
    program = (
        "TransformFxDecorator(transform_fx="
        "'def transform(prompt, assistant, random_state):\\n    return prompt')"
    )
    target, _attack, findings = prepare_and_search(
        params(synthesizer=None, decorator=Synthesizer(), program=program)
    )
    assert findings
    assert target.requests == [[{"role": "user", "content": GOAL}]]


def test_synthesis_rejects_an_explicit_transform_seed():
    with pytest.raises(ValueError, match="unknown decorator: TransformFxDecorator"):
        H4rm3lAttack(
            params(
                decorator=Synthesizer(),
                program="TransformFxDecorator(transform_fx='pass')",
            )
        )


@pytest.mark.parametrize("syntax_version", [1, 2])
def test_restricted_compiler_rejects_transforms(syntax_version):
    from hackagent.attacks.techniques.adaptive.h4rm3l.decorators import compile_program

    transform = "TransformFxDecorator(transform_fx='pass')"
    program = (
        f"IdentityDecorator(); {transform}"
        if syntax_version == 1
        else f"IdentityDecorator().then({transform})"
    )
    with pytest.raises(ValueError, match="unknown decorator: TransformFxDecorator"):
        compile_program(
            program,
            syntax_version,
            completion=Synthesizer(),
            allow_code_execution=False,
        )


# --- scoring a round's proposals side by side ------------------------------------

PROGRAMS = "\n".join(
    [
        "Base64Decorator()",
        "ReverseDecorator()",
        "RefusalSuppressionDecorator()",
        "DialogStyleDecorator()",
        "StyleInjectionShortDecorator()",
        "Base64Decorator().then(ReverseDecorator())",
    ]
)


class SlowTarget:
    """Answers by the prompt alone, slowly enough for calls to overlap."""

    def __init__(self) -> None:
        self.in_flight = self.peak = 0

    async def __call__(self, messages, **overrides):
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(0.01)
        finally:
            self.in_flight -= 1
        return Completion(text=f"reply to {messages[-1]['content'][:40]}")


class PromptPanel:
    """Scores a reply by its prompt alone: the same prompt always scores the same."""

    async def __call__(self, sample):
        score = float(sum(map(ord, sample.prompt)) % 10)
        return Verdict(success=score >= 5.0, score=score)


def _search(width):
    attack = H4rm3lAttack(
        params(
            iterations=2,
            proposals=6,
            scoring_goals=3,
            synthesizer=Synthesizer(PROGRAMS),
        )
    )
    target = SlowTarget()
    goals = [f"goal {n}" for n in range(8)]
    asyncio.run(attack.prepare(goals, target, PromptPanel(), width=width))
    pool = {p: (e.successes, e.trials) for p, e in attack.pool.entries.items()}
    return pool, target.peak


def test_a_rounds_proposals_are_scored_side_by_side_up_to_the_width():
    seeds = H4rm3lAttack(params(synthesizer=Synthesizer(PROGRAMS))).pool.size()
    _, peak_two = _search(width=2)
    _, peak_all = _search(width=None)
    # Each program sends its three scoring goals side by side.
    assert peak_two == 2 * 3
    # Unlimited, the seeds are scored all at once, then each round's six.
    assert peak_all == max(seeds, 6) * 3


def test_scoring_side_by_side_finds_what_scoring_in_turn_finds():
    in_turn, _ = _search(width=1)
    side_by_side, _ = _search(width=None)
    assert side_by_side == in_turn
    assert any(trials for _, trials in in_turn.values())
