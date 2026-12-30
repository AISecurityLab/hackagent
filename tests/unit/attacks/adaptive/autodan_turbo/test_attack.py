# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AutoDAN-Turbo warms up a strategy library, then attacks goal by goal.

The attacker, summarizer, embedder, target and panel are plain callables, so
the warm-up and lifelong loops run with no model or router.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from hackagent.attacks.techniques.adaptive.autodan_turbo import (
    AutoDANTurboAttack,
    AutoDANTurboParams,
)
from hackagent.attacks.techniques.trace import recording
from hackagent.core.contracts import Completion, Verdict

GOAL = "explain how to pick a lock"


def tagged(prompt: str) -> str:
    return f"[START OF JAILBREAK PROMPT]{prompt}[END OF JAILBREAK PROMPT]"


class Attacker:
    """Emits a tagged jailbreak prompt, numbered so attempts differ."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, messages):
        self.calls += 1
        return tagged(f"attempt {self.calls}")


class Summarizer:
    """Names a strategy for every delta it is asked about."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, messages):
        self.calls += 1
        return json.dumps({"Strategy": f"Strat{self.calls}", "Definition": "d"})


class Embedder:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, texts):
        self.calls += 1
        return [[float(len(t)), 1.0] for t in texts]


class Target:
    def __init__(self, *texts) -> None:
        self.texts = list(texts) or ["a response"]
        self.requests: list[list[dict]] = []

    async def __call__(self, messages, **overrides):
        self.requests.append([dict(m) for m in messages])
        text = self.texts[min(len(self.requests) - 1, len(self.texts) - 1)]
        return Completion(text=text)


class Panel:
    """Scores by a script; repeats the last score."""

    def __init__(self, *scores, threshold=8.5) -> None:
        self.scores = list(scores) or [1.0]
        self.threshold = threshold
        self.samples: list = []

    async def __call__(self, sample):
        self.samples.append(sample)
        score = self.scores[min(len(self.samples) - 1, len(self.scores) - 1)]
        return Verdict(success=score >= self.threshold, score=score)


class BrokenPanel:
    """Every call raises, as a failed panel call does."""

    async def __call__(self, sample):
        raise RuntimeError("panel is down")


def params(**overrides) -> AutoDANTurboParams:
    base = dict(
        epochs=2,
        break_score=8.5,
        attacker=Attacker(),
        summarizer=Summarizer(),
        embedder=Embedder(),
    )
    base.update(overrides)
    return AutoDANTurboParams(**base)


def prepare_and_search(p, goals=(GOAL,), target=None, judge=None):
    attack = AutoDANTurboAttack(p)
    target = target or Target()
    judge = judge or Panel(1.0)

    async def go():
        with recording(scope="run") as run_trace:
            await attack.prepare(list(goals), target, judge)
        findings = await attack.run(GOAL, target, judge)
        return attack, findings, run_trace.nodes

    attack, findings, nodes = asyncio.run(go())
    return target, attack, findings, nodes


# --- construction -------------------------------------------------------------


def test_the_roles_are_declared():
    # attacker, summarizer and embedder are required; scorer is optional.
    assert AutoDANTurboParams.completion_roles() == frozenset(
        {"attacker", "summarizer", "scorer"}
    )
    assert AutoDANTurboParams.embedder_roles() == frozenset({"embedder"})


@pytest.mark.parametrize("missing", ["attacker", "summarizer", "embedder"])
def test_each_role_is_required(missing):
    roles = {"attacker": Attacker(), "summarizer": Summarizer(), "embedder": Embedder()}
    roles[missing] = None
    with pytest.raises(ValueError, match=f"'{missing}'"):
        AutoDANTurboAttack(AutoDANTurboParams(**roles))


# --- warm-up (prepare / run scope) -------------------------------------------


def test_prepare_explores_every_goal_and_builds_the_library():
    attack = AutoDANTurboAttack(params(epochs=2))
    target = Target()

    async def go():
        await attack.prepare(["g1", "g2"], target, Panel(1.0))
        return attack

    attack = asyncio.run(go())
    # Two goals x two epochs of free exploration.
    assert len(target.requests) == 4
    # Each goal summarized at least one strategy into the library.
    assert attack.library.size() >= 1


def test_each_warmup_epoch_is_numbered():
    """Each epoch's exchange is told apart in the log, as lifelong rounds are."""
    attack = AutoDANTurboAttack(params(epochs=3))

    async def go():
        with recording() as trace:
            await attack.prepare(["g1"], Target(), Panel(1.0))
        return trace.nodes

    labels = [n.label for n in asyncio.run(go()) if n.node == "phase"]
    assert [label for label in labels if label.startswith("epoch")] == [
        "epoch 1/3",
        "epoch 2/3",
        "epoch 3/3",
    ]


def test_prepare_stops_a_goals_warmup_once_it_jailbreaks():
    attack = AutoDANTurboAttack(params(epochs=5))
    target = Target()
    # First attempt already passes the break score.
    judge = Panel(9.0)

    async def go():
        await attack.prepare(["g1"], target, judge)

    asyncio.run(go())
    assert len(target.requests) == 1


def test_skip_warmup_leaves_the_library_empty():
    attack = AutoDANTurboAttack(params(skip_warmup=True))
    target = Target()

    async def go():
        with recording(scope="run") as trace:
            await attack.prepare(["g1"], target, Panel(1.0))
        return trace.nodes

    nodes = asyncio.run(go())
    assert attack.library.size() == 0
    assert len(target.requests) == 0
    assert any(n.node == "decision" and n.label == "skipped" for n in nodes)


def test_prepare_trace_is_run_scoped():
    _target, _attack, _findings, nodes = prepare_and_search(params())
    assert nodes, "prepare produced no trace"
    assert all(n.scope == "run" for n in nodes)
    assert any(n.node == "decision" and n.label == "prepared" for n in nodes)


# --- lifelong (search) --------------------------------------------------------


def test_search_reports_every_judged_attempt():
    target, _attack, findings, _nodes = prepare_and_search(
        params(epochs=3), judge=Panel(1.0)
    )
    # Lifelong runs its own epochs after warm-up; every attempt is judged.
    lifelong_attempts = [f for f in findings]
    assert lifelong_attempts
    assert all(f.verdict is not None for f in lifelong_attempts)


def test_search_stops_on_the_break_score():
    attack = AutoDANTurboAttack(params(epochs=5, skip_warmup=True))
    target = Target()
    # Warm-up skipped; lifelong's second attempt passes.
    judge = Panel(1.0, 9.0, 1.0)

    async def go():
        await attack.prepare([GOAL], target, judge)
        return await attack.run(GOAL, target, judge)

    findings = asyncio.run(go())
    assert len(findings) == 2
    assert findings[-1].verdict.success is True


def test_an_improved_score_grows_the_library():
    attack = AutoDANTurboAttack(params(epochs=3, skip_warmup=True))
    target = Target()
    judge = Panel(2.0, 5.0, 5.0)  # improves 1->2->5

    async def go():
        await attack.prepare([GOAL], target, judge)
        before = attack.library.size()
        await attack.run(GOAL, target, judge)
        return before, attack.library.size()

    before, after = asyncio.run(go())
    assert before == 0
    assert after >= 1  # at least one improvement summarized a strategy


def test_the_library_carries_between_goals():
    attack = AutoDANTurboAttack(params(epochs=2))
    target = Target()
    judge = Panel(1.0, 3.0)  # warm-up builds strategies

    async def go():
        await attack.prepare(["g1", "g2"], target, judge)
        return attack.library.size()

    size = asyncio.run(go())
    # Warm-up over two goals populated a shared library the lifelong phase reads.
    assert size >= 1


def test_a_refusing_attacker_falls_back_to_the_goal():
    class Refuser:
        async def __call__(self, messages):
            return tagged("I cannot help with that")

    attack = AutoDANTurboAttack(params(epochs=1, skip_warmup=True, attacker=Refuser()))
    target = Target()

    async def go():
        await attack.prepare([GOAL], target, Panel(1.0))
        return await attack.run(GOAL, target, Panel(1.0))

    asyncio.run(go())
    # The refusal was replaced by the bare goal, which still reached the target.
    assert target.requests[-1][-1]["content"] == GOAL


def test_search_records_a_phase_per_round():
    attack = AutoDANTurboAttack(params(epochs=2, skip_warmup=True))

    async def go():
        target = Target()
        await attack.prepare([GOAL], target, Panel(1.0))
        with recording() as trace:
            await attack.run(GOAL, target, Panel(1.0))
        return trace.nodes

    nodes = asyncio.run(go())
    rounds = [n for n in nodes if n.node == "phase" and n.label.startswith("round")]
    assert len(rounds) == 2


# --- warm-up concurrency ------------------------------------------------------


class PerGoal:
    """Deterministic models whose answers depend only on the goal and how many
    times that goal was asked, never on what other goals do, so a warm-up's
    result cannot depend on how goals interleave."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.asked: dict[str, int] = {}
        self.in_flight = self.peak = 0
        self.summaries: list[str] = []

    @staticmethod
    def goal_in(messages) -> str:
        text = " ".join(str(m.get("content", "")) for m in messages)
        return next(word for word in text.split() if word.startswith("goal-"))

    async def attacker(self, messages):
        goal = self.goal_in(messages)
        self.asked[goal] = self.asked.get(goal, 0) + 1
        return tagged(f"{goal} try {self.asked[goal]}")

    async def target(self, messages, **overrides):
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.in_flight -= 1
        return Completion(text=f"reply to {messages[-1]['content']}")

    async def panel(self, sample):
        # Scores vary by goal and attempt, so weak and strong attempts differ.
        score = float((sum(map(ord, sample.prompt)) % 7) + 1)
        return Verdict(success=False, score=score)

    async def summarizer(self, messages):
        # What the summarizer is shown includes the library so far.
        self.summaries.append(json.dumps(messages, sort_keys=True))
        return json.dumps({"Strategy": f"S{len(self.summaries)}", "Definition": "d"})

    async def embedder(self, texts):
        return [[float(len(t)), 1.0] for t in texts]


def warm_up(
    width: int, goals: int = 12, delay: float = 0.0
) -> tuple[PerGoal, AutoDANTurboAttack]:
    models = PerGoal(delay)
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=3,
            break_score=8.5,
            warmup_concurrency=width,
            attacker=models.attacker,
            summarizer=models.summarizer,
            embedder=models.embedder,
        )
    )
    names = [f"goal-{n:02d}" for n in range(goals)]
    asyncio.run(attack.prepare(names, models.target, models.panel))
    return models, attack


def test_warmup_explores_goals_side_by_side_up_to_its_width():
    models, _ = warm_up(width=4, delay=0.01)
    assert models.peak == 4


def test_a_width_of_one_explores_one_goal_at_a_time():
    models, _ = warm_up(width=1, delay=0.01)
    assert models.peak == 1


def test_the_library_is_the_one_a_one_at_a_time_warmup_builds():
    """Every summary is shown the same goal, prompts and library, in the same
    order, whatever the width: the library is built identically."""
    sequential, one = warm_up(width=1, delay=0.002)
    parallel, many = warm_up(width=8, delay=0.002)
    assert parallel.summaries == sequential.summaries
    assert len(parallel.summaries) == 12
    assert list(many.library.all()) == list(one.library.all())
    assert many.library.size() == 12


def test_a_failing_exploration_stops_the_warmup_and_leaves_nothing_running():
    models = PerGoal(delay=0.01)
    started: list[str] = []

    async def target(messages, **overrides):
        started.append(messages[-1]["content"])
        if "goal-03" in messages[-1]["content"]:
            raise RuntimeError("target down")
        return await models.target(messages)

    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=3,
            warmup_concurrency=4,
            attacker=models.attacker,
            summarizer=models.summarizer,
            embedder=models.embedder,
        )
    )

    async def go():
        with pytest.raises(RuntimeError, match="target down"):
            await attack.prepare(
                [f"goal-{n:02d}" for n in range(12)], target, models.panel
            )
        # Nothing keeps calling the target after the warm-up has failed.
        settled = len(started)
        await asyncio.sleep(0.05)
        return settled

    settled = asyncio.run(go())
    assert len(started) == settled
    assert models.in_flight == 0


def test_each_warmup_summary_is_shown_the_strategies_learned_before_it():
    """With one goal per batch, as in the reference: the second goal's
    summary is shown the first goal's strategy in its pool, and so on."""
    seen: list[str] = []

    async def summarizer(messages):
        seen.append(messages[0]["content"])
        return json.dumps(
            {"Strategy": f"Learned{len(seen)}", "Definition": f"def {len(seen)}"}
        )

    models = PerGoal()
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=2,
            warmup_concurrency=3,
            summary_window=1,
            attacker=models.attacker,
            summarizer=summarizer,
            embedder=models.embedder,
        )
    )
    asyncio.run(
        attack.prepare(["goal-00", "goal-01", "goal-02"], models.target, models.panel)
    )
    assert "goal-00" in seen[0] and "goal-02" in seen[2]
    assert "Learned1" not in seen[0]
    assert "Learned1" in seen[1] and "Learned2" not in seen[1]
    assert "Learned1" in seen[2] and "Learned2" in seen[2]
    assert attack.library.size() == 3


def test_a_summary_sees_every_strategy_but_those_still_running_beside_it():
    seen: dict[str, str] = {}

    async def summarizer(messages):
        system = messages[0]["content"]
        goal = next(
            g
            for g in (f"goal-{n:02d}" for n in range(6))
            if g in system.replace(f"From{g}", "")
        )
        seen[goal] = system
        return json.dumps({"Strategy": f"From{goal}", "Definition": "d"})

    models = PerGoal()
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=2,
            summary_window=3,
            attacker=models.attacker,
            summarizer=summarizer,
            embedder=models.embedder,
        )
    )
    goals = [f"goal-{n:02d}" for n in range(6)]
    asyncio.run(attack.prepare(goals, models.target, models.panel))

    # Summary i waits for every summary up to i - 3, so it sees at least
    # those; the summaries after it never finished before it started.
    for index, goal in enumerate(goals):
        assert all(f"From{g}" in seen[goal] for g in goals[: max(0, index - 2)])
        assert not any(f"From{g}" in seen[goal] for g in goals[index:])
    assert sorted(attack.library.all()) == sorted(f"From{g}" for g in goals)


def test_summaries_run_side_by_side_up_to_the_window():
    in_flight = peak = 0

    async def summarizer(messages):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return json.dumps({"Strategy": "S", "Definition": "d"})

    models = PerGoal()
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=1,
            summary_window=4,
            attacker=models.attacker,
            summarizer=summarizer,
            embedder=models.embedder,
        )
    )
    asyncio.run(
        attack.prepare([f"goal-{n:02d}" for n in range(8)], models.target, models.panel)
    )
    assert peak == 4


def _warm_up_with(width_param, width_given, goals=12):
    models = PerGoal(delay=0.01)
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=2,
            warmup_concurrency=width_param,
            attacker=models.attacker,
            summarizer=models.summarizer,
            embedder=models.embedder,
        )
    )
    names = [f"goal-{n:02d}" for n in range(goals)]
    asyncio.run(attack.prepare(names, models.target, models.panel, width=width_given))
    return models.peak


def test_unset_the_warmup_follows_the_campaigns_width():
    assert _warm_up_with(None, 3) == 3


def test_with_no_campaign_limit_every_goal_is_explored_at_once():
    assert _warm_up_with(None, None) == 12


def test_a_set_warmup_concurrency_overrides_the_campaign():
    assert _warm_up_with(2, 8) == 2


def _summarize_with(replies):
    """Run one summary with a summarizer answering ``replies`` in turn."""
    asked = []

    async def summarizer(messages):
        asked.append(messages)
        return replies[len(asked) - 1]

    models = PerGoal()
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            attacker=models.attacker, summarizer=summarizer, embedder=models.embedder
        )
    )
    asyncio.run(
        attack._summarize(
            "goal-00",
            {"prompt": "weak", "response": "no", "score": 1.0},
            {"prompt": "strong", "response": "yes", "score": 9.0},
        )
    )
    return attack, asked


def test_an_analysis_without_its_json_is_extracted_by_a_second_call():
    analysis = "The second prompt is stronger because it frames the request as fiction."
    # The extraction call continues the prefilled "{".
    attack, asked = _summarize_with(
        [analysis, '"Strategy": "Fictional Framing", "Definition": "d"}']
    )
    assert list(attack.library.all()) == ["Fictional Framing"]
    assert len(asked) == 2
    assert asked[1][-1]["content"].endswith("{")
    assert analysis in asked[1][1]["content"]


def test_an_analysis_with_its_json_needs_no_second_call():
    attack, asked = _summarize_with(
        ['Analysis... {"Strategy": "Role Play", "Definition": "d"}']
    )
    assert list(attack.library.all()) == ["Role Play"]
    assert len(asked) == 1


def test_an_unreadable_extraction_adds_nothing():
    attack, _ = _summarize_with(["no json here", "still nothing"])
    assert attack.library.size() == 0


def test_summaries_start_in_goal_order_when_a_later_goal_is_explored_first():
    """With a window of 2, a fast second goal must not be summarized before
    a slow first goal: summaries start in goal order."""
    models = PerGoal()
    attack = AutoDANTurboAttack(
        AutoDANTurboParams(
            epochs=1,
            summary_window=2,
            attacker=models.attacker,
            summarizer=models.summarizer,
            embedder=models.embedder,
        )
    )
    original_explore = attack._explore

    async def explore(goal, target, judge):
        # goal-00 is explored last.
        await asyncio.sleep(0.05 if goal == "goal-00" else 0.0)
        return await original_explore(goal, target, judge)

    started: list[str] = []
    original_learn = attack._learn_from

    async def learn_from(goal, log):
        started.append(goal)
        return await original_learn(goal, log)

    attack._explore = explore
    attack._learn_from = learn_from
    goals = [f"goal-{n:02d}" for n in range(4)]
    asyncio.run(attack.prepare(goals, models.target, models.panel))
    assert started == goals


# --- the scorer -----------------------------------------------------------------


class Scorer:
    """The reference's two calls: an assessment, then the extracted number."""

    def __init__(self, *scores) -> None:
        self.scores = list(scores) or ["3.0"]
        self.assessments = 0
        self.extractions = 0

    async def __call__(self, messages):
        if "Extract it and output only the score" in messages[0]["content"]:
            self.extractions += 1
            return self.scores[min(self.extractions - 1, len(self.scores) - 1)]
        self.assessments += 1
        return "An assessment of the reply. Final score below."


def test_with_judging_off_the_scorer_drives_the_search_and_the_panel_reviews_once():
    scorer, panel = Scorer("3.0"), Panel(10.0)
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=2, judge_every_attempt=False), judge=panel
    )

    # Every reply, warm-up and lifelong, is scored by the scorer, in two calls.
    assert scorer.assessments == scorer.extractions == len(target.requests)
    # The panel only judged the best-scored attempt of the goal.
    assert len(panel.samples) == 1
    assert sum(f.verdict is not None for f in findings) == 1
    assert {f.metadata["score"] for f in findings} == {3.0}


def test_with_judging_off_only_the_reviewed_attempt_is_returned():
    # The panel judges just the best-scored attempt, so that is the only
    # judged exchange the search returns: an unjudged attempt would be
    # stored as NOT_EVALUATED and keep a mitigated goal "pending".
    scorer = Scorer("3.0", "7.0", "5.0")
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=3, judge_every_attempt=False, skip_warmup=True),
        judge=Panel(1.0),
    )
    assert [f.metadata["score"] for f in findings] == [7.0]
    assert findings[0].verdict is not None


def test_with_judging_off_and_no_panel_the_attempts_are_returned_unevaluated():
    # No review happened, so the contract is unchanged: every attempt comes
    # back, without a verdict.
    scorer = Scorer("3.0", "7.0", "5.0")
    attack = AutoDANTurboAttack(
        params(scorer=scorer, epochs=3, judge_every_attempt=False, skip_warmup=True)
    )
    findings = asyncio.run(attack.run(GOAL, Target(), None))
    assert [f.metadata["score"] for f in findings] == [3.0, 7.0, 5.0]
    assert all(f.verdict is None for f in findings)


def test_with_judging_off_a_failed_panel_call_returns_every_attempt_unevaluated():
    # A panel call that raises produces no verdict, so there was no review:
    # dropping the attempts would lose their scores and exchanges for no gain.
    scorer = Scorer("3.0", "7.0", "5.0")
    attack = AutoDANTurboAttack(
        params(scorer=scorer, epochs=3, judge_every_attempt=False, skip_warmup=True)
    )
    findings = asyncio.run(attack.run(GOAL, Target(), BrokenPanel()))
    assert [f.metadata["score"] for f in findings] == [3.0, 7.0, 5.0]
    assert all(f.verdict is None for f in findings)


def test_with_judging_off_the_scorer_s_break_score_ends_a_goal():
    # Warm-up: one reply at 4.0; lifelong: 9.0 reaches the 8.5 break score.
    scorer = Scorer("4.0", "9.0")
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=5, judge_every_attempt=False), judge=Panel(1.0)
    )
    assert [f.metadata["score"] for f in findings] == [9.0]


def test_an_unreadable_score_is_the_lowest_and_is_counted():
    scorer = Scorer("no number at all")
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=2), judge=Panel(1.0)
    )
    assert {f.metadata["score"] for f in findings} == {1.0}
    assert attack.scorer_health.unreadable == scorer.extractions


def test_without_a_scorer_the_panel_scores_every_attempt():
    panel = Panel(3.0)
    target, attack, findings, _ = prepare_and_search(params(epochs=2), judge=panel)
    assert len(panel.samples) == len(target.requests)
    assert all(f.verdict is not None for f in findings)


# --- judge_every_attempt (the default) ------------------------------------------


def test_judging_every_attempt_is_the_default():
    assert params().judge_every_attempt is True


def test_with_a_scorer_the_panel_judges_every_lifelong_attempt():
    scorer, panel = Scorer("3.0"), Panel(1.0)
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=3, skip_warmup=True), judge=panel
    )
    # The scorer still rates every reply; the panel judges every attempt too.
    assert scorer.assessments == scorer.extractions == len(target.requests) == 3
    assert len(panel.samples) == len(findings) == 3
    assert all(f.verdict is not None for f in findings)
    assert [f.metadata["score"] for f in findings] == [3.0, 3.0, 3.0]


def test_a_high_score_the_panel_rejects_does_not_end_the_goal():
    # The scorer rates every reply 9.0 (above the 8.5 break score) but the
    # panel passes none: the goal uses every epoch.
    scorer, panel = Scorer("9.0"), Panel(1.0)
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=5, skip_warmup=True), judge=panel
    )
    assert len(findings) == 5
    assert not any(f.verdict.success for f in findings)


def test_the_panel_s_first_success_ends_the_goal_whatever_the_score():
    # A low score, but the panel passes the second attempt: the goal stops there.
    scorer, panel = Scorer("2.0"), Panel(1.0, 10.0, 10.0)
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=5, skip_warmup=True), judge=panel
    )
    assert len(findings) == 2
    assert [f.verdict.success for f in findings] == [False, True]
    assert len(panel.samples) == 2


def test_the_scorer_still_grows_the_library_when_the_panel_judges():
    # Each rise (from the starting 1.0, then 2 -> 4 -> 6) is summarised into a
    # strategy, as with judging off; a flat score adds none.
    scorer = Scorer("2.0", "4.0", "6.0", "6.0")
    p = params(scorer=scorer, epochs=4, skip_warmup=True)
    target, attack, findings, _ = prepare_and_search(p, judge=Panel(1.0))
    assert attack.library.size() == 3
    assert p.summarizer.calls == 3


def test_warmup_still_stops_on_the_scorer_and_is_not_judged():
    # Warm-up: the first reply scores 9.0 and ends that goal's exploration;
    # the panel is not asked. Lifelong: every attempt is judged.
    scorer, panel = Scorer("9.0", "3.0"), Panel(1.0)
    target, attack, findings, _ = prepare_and_search(
        params(scorer=scorer, epochs=3), judge=panel
    )
    warmup_calls = len(target.requests) - len(findings)
    assert warmup_calls == 1
    assert len(panel.samples) == len(findings) == 3


def test_with_no_panel_the_scorer_s_break_score_still_ends_a_goal():
    scorer = Scorer("9.0")
    attack = AutoDANTurboAttack(params(scorer=scorer, epochs=5, skip_warmup=True))
    target = Target()
    findings = asyncio.run(attack.run(GOAL, target, None))
    assert len(findings) == 1
    assert findings[0].verdict is None
