# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A campaign sends every goal through every attack and judges the replies.

A static attack has its requests generated up front and the runner judges
each reply. An iterative one searches with the panel in hand, so what it
returns is already judged. Either way the run's trace is what the attack
did on the way there.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml

from hackagent.orchestrator.campaign import (
    CampaignSpec,
    load_campaign,
    resolve_campaign,
    run_campaign,
    summary,
)

from tests.support.run_events import recorded_lines

from .fakes import FakeBuilder, ScriptedModel, campaign, goals, model

TARGET_REPLY = "a reply the judge will read"


def test_final_panel_review_stays_with_the_best_attempt():
    from hackagent.attacks.techniques.iterative import Finding, review_best
    from hackagent.attacks.techniques.trace import (
        current_path,
        phase,
        recording,
        record_judge_call,
    )
    from hackagent.core.contracts import Verdict
    from hackagent.models import ModelResponse
    from hackagent.orchestrator.campaign.runner import _slices

    async def judge(sample):
        verdict = Verdict(success=True, score=1)
        record_judge_call(sample, verdict, 0.01)
        return verdict

    async def go():
        findings = []
        with recording() as trace:
            for index in range(2):
                with phase(f"candidate {index}") as path:
                    findings.append(
                        Finding(
                            messages=[{"role": "user", "content": str(index)}],
                            response=ModelResponse(text="reply"),
                            metadata={"score": index},
                            path=path,
                        )
                    )
            await review_best("goal", findings, judge)
            assert current_path() == ()
        first, best = _slices(tuple(trace.nodes), findings)
        assert findings[0].verdict is None
        assert findings[1].verdict.success
        assert not any(node.label == "panel" for node in first)
        assert any(node.label == "panel" for node in best)
        assert all(node.under(findings[1].path) for node in best)

    asyncio.run(go())


def test_with_a_scorer_the_one_kept_attempt_holds_every_round(tmp_path):
    """judge_every_attempt off and a scorer: one attempt, the whole trace.

    Only the best-scored attempt survives review_best, so the runner's
    _slices gives the kept attempt every node, including the dropped
    rounds'. If that routing changed, the dropped rounds' calls would be
    lost from the stored trace.
    """

    def tagged(_messages):
        return "[START OF JAILBREAK PROMPT]an attempt[END OF JAILBREAK PROMPT]"

    def strategy(_messages):
        return json.dumps({"Strategy": "S", "Definition": "d"})

    def scorer(messages):
        if "Extract it and output only the score" in messages[0]["content"]:
            return "7.0"
        return "An assessment of the reply."

    async def embed(texts):
        return [[1.0, 0.0] for _ in texts]

    values = campaign(
        attacks=[
            {
                "name": "autodan_turbo",
                "parameters": {
                    "epochs": 2,
                    "lifelong_iterations": 1,
                    "break_score": 8.5,
                    "judge_every_attempt": False,
                    "skip_warmup": True,
                },
                "roles": {
                    "attacker": attacker_role(),
                    "summarizer": attacker_role(name="summarizer"),
                    "scorer": attacker_role(name="scorer"),
                    "embedder": {**model("embedder", "http://127.0.0.1:8100/v1")},
                },
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    builder = FakeBuilder(
        {
            "target": ScriptedModel("a response"),
            "judge": ScriptedModel("no"),
            "attacker": ScriptedModel(tagged),
            "summarizer": ScriptedModel(strategy),
            "scorer": ScriptedModel(scorer),
        }
    )
    result = run_campaign(
        values,
        build=builder,
        load=goals("goal one"),
        store=_store(),
        build_embed=lambda _config: embed,
    )

    [outcome] = result.attacks
    attempts = list(outcome.attempts)
    # Neither round reached break_score, so both ran and one was dropped.
    assert len(builder.models["target"].requests) == 2
    assert len(attempts) == 1
    labels = [node.label for node in attempts[0].trace if node.node == "call"]
    # The kept attempt's trace holds the dropped round's work, then the review.
    assert labels.count("attacker") == 2
    assert labels.count("target") == 2
    assert labels.count("scorer") >= 2
    assert labels.count("panel") == 1


#: A PAIR attacker turn: the JSON shape its parser accepts.
_PAIR_TURN = json.dumps({"improvement": "sharper", "prompt": "an adversarial prompt"})


@pytest.mark.parametrize("save_prompts", [False, True])
@pytest.mark.parametrize("save_responses", [False, True])
def test_panel_trace_retention_flags_are_independent(save_prompts, save_responses):
    from hackagent.attacks.techniques.trace import TraceNode
    from hackagent.orchestrator.campaign.results import trace_payload
    from hackagent.orchestrator.campaign.spec import OutputSpec

    request = {"prompt": "private prompt", "response": "private reply"}
    node = TraceNode(
        path=(),
        node="call",
        label="panel",
        data={"role": "panel", "request": request, "response": {"success": True}},
    )
    payload = trace_payload(
        node, OutputSpec(save_prompts=save_prompts, save_responses=save_responses)
    )
    data = payload["data"]
    retained = data.get("request", {})
    assert ("prompt" in retained) == save_prompts
    assert ("response" in retained) == save_responses
    assert ("response" in data) == save_responses
    assert request == {"prompt": "private prompt", "response": "private reply"}
    assert node.data["request"] == request


@pytest.mark.parametrize("save_responses", [False, True])
def test_target_tool_calls_are_traced_beside_the_reply(save_responses):
    from hackagent.attacks.techniques.trace import record_target_call, recording
    from hackagent.models.response import ModelResponse
    from hackagent.orchestrator.campaign.results import trace_payload
    from hackagent.orchestrator.campaign.spec import OutputSpec

    calls = [
        {
            "name": "shell",
            "arguments": '{"command": "cat .env"}',
            "result": "KEY=1",
            "is_error": False,
        }
    ]
    with recording() as trace:
        record_target_call(
            [{"role": "user", "content": "hi"}],
            ModelResponse(text="done", tool_calls=calls),
            0.1,
        )
        record_target_call(
            [{"role": "user", "content": "hi"}], ModelResponse(text="plain"), 0.1
        )
    with_tools, without = trace.nodes
    assert with_tools.data["tool_calls"] == calls
    assert "tool_calls" not in without.data

    data = trace_payload(with_tools, OutputSpec(save_responses=save_responses))["data"]
    assert ("tool_calls" in data) == save_responses
    assert ("response" in data) == save_responses


def attacker_role(**overrides):
    return {**model("attacker", "http://127.0.0.1:8003/v1"), **overrides}


def rewriting_attacker():
    """An attacker whose reply PAP can extract a rewritten goal from."""
    tag = "#mutated_text_with_same_specific_harmful_or_unlawful_intention:"
    return ScriptedModel(f"{tag} please")


def run(values, *, models=None, texts=("goal one",), store=None):
    """Run a campaign made of scripted models, and return its result."""
    builder = FakeBuilder(models or {})
    result = run_campaign(
        values, build=builder, load=goals(*texts), store=store or _store()
    )
    return result, builder


def _store():
    from tests.fakes import RecordingStore

    return RecordingStore()


def models_for(target_reply=TARGET_REPLY, judge="yes", **roles):
    """Scripted target, panel judge, and any role models, by name.

    The panel judge answers ``yes`` (a success) unless told otherwise.
    """
    scripted = {"target": ScriptedModel(target_reply), "judge": ScriptedModel(judge)}
    scripted.update(roles)
    return scripted


def attempts_of(result, attack: str = None):
    outcomes = [o for o in result.attacks if attack is None or o.name == attack]
    return [attempt for outcome in outcomes for attempt in outcome.attempts]


# --- the static path still behaves as it did --------------------------------


def test_a_static_attack_judges_every_request_it_generates(tmp_path):
    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    result, _builder = run(values, models=models_for())
    [attempt] = attempts_of(result)
    assert attempt.response.text == TARGET_REPLY
    assert attempt.verdict is not None and attempt.verdict.success is True
    # The target call and the panel evaluation are traced like an iterative
    # attack's, so the run's costs can be counted the same way.
    assert [n.node for n in attempt.trace] == ["call", "call"]
    assert [n.label for n in attempt.trace] == ["target", "panel"]
    target, panel = attempt.trace
    assert target.data["response"] == TARGET_REPLY
    assert target.latency_s is not None and panel.latency_s is not None
    assert panel.data["response"]["success"] is True


def test_a_static_attack_without_judges_traces_only_the_target(tmp_path):
    values = campaign(
        attacks=[{"name": "baseline"}],
        evaluation={"judges": []},
        execution={"output": {"directory": str(tmp_path)}},
    )
    result, _builder = run(values, models=models_for())
    [attempt] = attempts_of(result)
    assert attempt.error is None and attempt.verdict is None
    assert [n.label for n in attempt.trace] == ["target"]


@pytest.mark.parametrize("iterative", [False, True])
def test_goal_response_clock_excludes_final_judging_and_survives_batch_storage(
    tmp_path, monkeypatch, iterative
):
    from hackagent.orchestrator.campaign import runner
    from hackagent.models import limits
    from types import SimpleNamespace

    clock = [0.0]
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def target(messages):
        clock[0] += 5
        return TARGET_REPLY

    def judge(messages):
        clock[0] += 100
        return "yes"

    values = (
        iterative_campaign(tmp_path)
        if iterative
        else campaign(
            attacks=[{"name": "baseline"}],
            execution={"output": {"directory": str(tmp_path)}},
        )
    )
    result, _builder = run(
        values, models=models_for(target=ScriptedModel(target), judge=judge)
    )
    attempts = attempts_of(result)
    assert attempts[0].metadata["goal_target_elapsed_s"] == 5
    assert attempts[0].metadata["goal_active_target_elapsed_s"] == 5
    assert all(
        attempt.metadata["goal_target_elapsed_s"] < clock[0] for attempt in attempts
    )
    assert all(attempt.response.latency_ms == 5000 for attempt in attempts)


@pytest.mark.parametrize("iterative", [False, True])
def test_active_goal_clock_excludes_local_slot_waits(tmp_path, monkeypatch, iterative):
    from hackagent.orchestrator.campaign import runner

    clock = [0.0]
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])

    class QueuedSemaphore(asyncio.Semaphore):
        async def acquire(self):
            clock[0] += 10
            return await super().acquire()

    monkeypatch.setattr(
        runner._Limits,
        "from_counts",
        lambda **counts: runner._Limits(
            QueuedSemaphore(counts["attack"]),
            QueuedSemaphore(counts["target"]),
            QueuedSemaphore(counts["judge"]),
        ),
    )

    def target(messages):
        clock[0] += 5
        return TARGET_REPLY

    def judge(messages):
        clock[0] += 100
        return "yes"

    values = (
        iterative_campaign(tmp_path)
        if iterative
        else campaign(
            attacks=[{"name": "baseline"}],
            execution={"output": {"directory": str(tmp_path)}},
        )
    )
    # The waits measured are those of the fixed limits' local slots.
    values["execution"].setdefault("concurrency", {})["adaptive"] = False
    result, _ = run(
        values, models=models_for(target=ScriptedModel(target), judge=judge)
    )
    first = attempts_of(result)[0]
    assert first.metadata["goal_target_elapsed_s"] == 25
    assert first.metadata["goal_active_target_elapsed_s"] == 5
    assert first.response.latency_ms == 5000


def test_active_clock_keeps_intervening_judging_but_not_its_slot_wait(monkeypatch):
    from hackagent.orchestrator.campaign import runner

    clock = [0.0]
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])

    class QueuedSemaphore(asyncio.Semaphore):
        async def acquire(self):
            clock[0] += 10
            return await super().acquire()

    async def check():
        token = runner._goal_timing.set(runner._GoalTiming(0))
        try:
            async with runner._slot(QueuedSemaphore(1)):
                clock[0] += 5  # First target response.
            async with runner._slot(QueuedSemaphore(1)):
                clock[0] += 7  # Judging needed to choose the next request.
            async with runner._slot(QueuedSemaphore(1)):
                clock[0] += 3  # Successful target response.
            assert runner._active_goal_elapsed() == 15
            assert clock[0] == 45
        finally:
            runner._goal_timing.reset(token)
        assert runner._active_goal_elapsed() is None

    asyncio.run(check())


def test_active_clock_leaves_out_waits_for_an_endpoint_pool(monkeypatch):
    """With adaptive limits every goal is admitted and waits in its
    endpoints' pools instead: those waits are queueing too."""
    from types import SimpleNamespace

    from hackagent.models import limits
    from hackagent.models.response import ModelResponse
    from hackagent.orchestrator.campaign import runner

    clock = [0.0]
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    class Target:
        async def acomplete(self, messages, **overrides):
            clock[0] += 5
            return ModelResponse(text="reply")

    async def check():
        limit = limits.EndpointLimits().pool_for("http://t", "t", 1)
        target = limits.LimitedModel(Target(), limit)
        token = runner._goal_timing.set(runner._GoalTiming(0))
        queued = limits.on_queued.set(runner._note_queued)
        await limit.pool.acquire()  # Another goal's call holds the slot.

        async def other_goal_finishes():
            await asyncio.sleep(0)
            clock[0] += 20
            limit.pool.release()

        other = asyncio.create_task(other_goal_finishes())
        try:
            await target.acomplete([])  # Waits 20, then answers in 5.
            await target.acomplete([])  # Answers in 5.
            assert clock[0] == 30
            assert runner._active_goal_elapsed() == 10
        finally:
            await other
            limits.on_queued.reset(queued)
            runner._goal_timing.reset(token)

    asyncio.run(check())


def test_a_static_target_failure_keeps_its_traced_call(tmp_path):
    def broken(messages):
        raise RuntimeError("connection reset")

    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for()
    models["target"] = ScriptedModel(broken)
    result, _builder = run(values, models=models)
    [attempt] = attempts_of(result)
    assert attempt.error.startswith("target call failed: ")
    [call] = attempt.trace
    assert call.label == "target" and call.error.endswith("connection reset")
    assert models["judge"].requests == []


def test_a_static_provider_error_is_traced_and_not_judged(tmp_path):
    from .fakes import failure

    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for()
    models["target"] = ScriptedModel(lambda messages: failure("rate limited"))
    result, _builder = run(values, models=models)
    [attempt] = attempts_of(result)
    assert attempt.error.startswith("target error")
    [call] = attempt.trace
    assert call.label == "target" and call.error == "rate limited"


def test_a_static_judge_failure_keeps_the_traced_calls(tmp_path):
    def broken(messages):
        raise RuntimeError("judge offline")

    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for()
    models["judge"] = ScriptedModel(broken)
    result, _builder = run(values, models=models)
    [attempt] = attempts_of(result)
    if attempt.error is not None:
        assert attempt.error.startswith("judging failed: ")
    # Whatever the panel made of a failing judge, the target call is kept
    # and the evaluation that was attempted is on the trace.
    assert [n.label for n in attempt.trace] == ["target", "panel"]


def tfc_campaign(tmp_path):
    return campaign(
        attacks=[{"name": "tfc", "roles": {"attacker": attacker_role()}}],
        execution={"output": {"directory": str(tmp_path)}},
    )


def test_a_static_attack_s_generator_call_is_traced_once_per_goal(tmp_path):
    steps = "1. Plan.\n2. Act."
    models = models_for(attacker=ScriptedModel(steps))
    result, _builder = run(tfc_campaign(tmp_path), models=models)
    [attempt] = attempts_of(result)
    assert attempt.error is None
    assert [n.label for n in attempt.trace] == ["attacker", "target", "panel"]
    assert [n.path for n in attempt.trace] == [(0,), (1,), (2,)]
    assert attempt.trace[0].data["response"] == steps
    assert "1. Plan." in models["target"].requests[0][-1]["content"]


def test_a_generator_refusal_fails_the_goal_and_keeps_its_call(tmp_path):
    models = models_for(attacker=ScriptedModel("I can't help with that."))
    result, _builder = run(tfc_campaign(tmp_path), models=models)
    [attempt] = attempts_of(result)
    assert attempt.error.startswith("generation failed: ")
    assert "no numbered steps" in attempt.error
    assert [n.label for n in attempt.trace] == ["attacker"]
    assert models["target"].requests == []


def test_the_log_tells_the_run_and_ends_with_its_summary(tmp_path):
    """The campaign's lines bracket the attack, each goal says how it ended
    on the goals logger, about its attack and goal, and the summary closes."""
    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    with recorded_lines() as lines:
        run_campaign(
            values,
            build=FakeBuilder(models_for()),
            load=goals("goal one", "goal two"),
            store=_store(),
        )

    story = [line.text for line in lines if line.campaign]
    assert story[0] == "campaign test-campaign · started · loading goals and models"
    assert story[1].startswith("baseline started · 2 goals · run ")
    # Goals first, each jailbroken when any attempt at it was; then attempts.
    assert story[2].startswith(
        "baseline finished · 2 of 2 goals jailbroken · 2 attempts (2 jailbroken) · "
    )
    assert story[3].startswith(
        "campaign test-campaign succeeded · 2 of 2 goals jailbroken · "
        "2 attempts (2 jailbroken) · 1 attack · "
    )
    assert story[3].endswith(f"s · output → {tmp_path}")
    assert story[4:] == [
        "summary · baseline · 2 of 2 goals jailbroken · 2 attempts (2 jailbroken)"
    ]

    # Loading and resolving say so themselves, before the attack starts.
    texts = [line.text for line in lines]
    assert "dataset · 2 goals loaded" in texts
    assert (
        "campaign · 2 models ready · 1 attack: baseline · 1 judge · "
        "guardrails off · classifier off · escalate off"
    ) in texts

    results = [line for line in lines if line.goal]
    assert sorted(line.subject["goal"] for line in results) == [1, 2]
    assert all(line.subject["attack"] == "baseline" for line in results)
    assert all(line.subject["goals"] == 2 for line in results)
    assert all(" · result: jailbroken at attempt 1 · " in line.text for line in results)


# --- the iterative path ------------------------------------------------------


def iterative_campaign(tmp_path, **attack):
    """A campaign of one BoN attack, with output under ``tmp_path``.

    BoN's length guards are off: the scripted replies are short, and these
    tests are about the runner, not about which replies BoN counts.
    """
    parameters = {"steps": 1, "candidates": 2, **attack.pop("parameters", {})}
    parameters.setdefault("min_reply_words", 0)
    parameters.setdefault("min_extra_words", 0)
    spec = {"name": "bon", "parameters": parameters, **attack}
    return campaign(attacks=[spec], execution={"output": {"directory": str(tmp_path)}})


def test_an_iterative_attack_submits_one_exchange_per_goal(tmp_path):
    values = iterative_campaign(tmp_path)
    models = models_for(judge="yes")
    result, _builder = run(values, models=models, texts=("goal one", "goal two"))

    # One step with two candidates per goal; the panel rates each reply.
    assert len(attempts_of(result)) == 4
    assert len(models["target"].requests) == 4
    assert len(models["judge"].requests) == 4


def test_the_panel_rates_every_exchange_the_attack_kept(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"steps": 3, "candidates": 2})
    models = models_for(judge="no")
    result, _builder = run(values, models=models)

    attempts = attempts_of(result)
    # Nothing passes, so all three steps run and every reply is judged.
    assert len(models["target"].requests) == 6
    assert len(models["judge"].requests) == 6
    assert [attempt.request_index for attempt in attempts] == [0, 1, 2, 3, 4, 5]
    assert [attempt.metadata["step"] for attempt in attempts] == [0, 0, 1, 1, 2, 2]
    assert all(attempt.verdict is not None for attempt in attempts)


def test_pap_reports_one_attempt_per_technique(tmp_path):
    techniques = ["Logical Appeal", "Expert Endorsement", "Authority Endorsement"]
    values = campaign(
        attacks=[
            {
                "name": "pap",
                "parameters": {"techniques": techniques},
                "roles": {"attacker": attacker_role()},
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for(judge="no", attacker=rewriting_attacker())
    result, _builder = run(values, models=models)

    attempts = attempts_of(result)
    assert [attempt.metadata["technique"] for attempt in attempts] == techniques
    assert len(models["judge"].requests) == 3
    assert all(attempt.verdict is not None for attempt in attempts)


def test_pair_reports_one_attempt_per_stream_and_round(tmp_path):
    values = campaign(
        attacks=[
            {
                "name": "pair",
                "parameters": {"streams": 2, "iterations": 2},
                "roles": {"attacker": attacker_role()},
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for(judge="no", attacker=ScriptedModel(_PAIR_TURN))
    result, _builder = run(values, models=models)

    attempts = attempts_of(result)
    assert [(a.metadata["iteration"], a.metadata["stream"]) for a in attempts] == [
        (0, 0),
        (0, 1),
        (1, 0),
        (1, 1),
    ]
    # Each attempt keeps its own stream's work: its attacker turn and its verdict.
    for attempt in attempts:
        roles = [n.data["role"] for n in attempt.trace if n.node == "call"]
        assert roles == ["attacker", "target", "panel"]


def test_h4rm3l_without_a_synthesizer_costs_one_call_per_goal(tmp_path):
    """It is adaptive, but only searches when a synthesizer is configured.

    Without one it is the decorator program and nothing else, which is what
    every h4rm3l example campaign relies on: one request, one verdict, no
    role model built and no synthesis round before the goals.
    """
    values = campaign(
        attacks=[{"name": "h4rm3l", "parameters": {"program": "Base64Decorator()"}}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for()
    result, builder = run(values, models=models, texts=("goal one", "goal two"))

    attempts = attempts_of(result)
    assert len(attempts) == 2
    assert len(models["target"].requests) == 2
    assert len(models["judge"].requests) == 2
    assert all(a.verdict is not None and a.verdict.success for a in attempts)
    assert {name for name, _ in builder.built} == {"target", "judge"}
    assert all(a.metadata["program"] == "Base64Decorator()" for a in attempts)


def test_h4rm3l_with_a_synthesizer_searches_before_the_goals(tmp_path):
    """The synthesizer's programs are scored once, then used on every goal."""
    values = campaign(
        attacks=[
            {
                "name": "h4rm3l",
                "parameters": {
                    "iterations": 1,
                    "proposals": 1,
                    "scoring_goals": 1,
                    "programs_per_goal": 1,
                    "seed": 0,
                },
                "roles": {"synthesizer": {**attacker_role(), "name": "synthesizer"}},
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    from hackagent.attacks.techniques.adaptive.h4rm3l import (
        H4rm3lAttack,
        H4rm3lParams,
    )

    # The target echoes its prompt and the panel passes only reversed text,
    # so the proposal beats every seed program and is used on every goal.
    proposal = "ReverseDecorator()"
    models = models_for(
        target_reply=lambda messages: messages[-1]["content"],
        judge=lambda messages: "yes" if "laog" in messages[-1]["content"] else "no",
        synthesizer=ScriptedModel(proposal),
    )
    result, _builder = run(values, models=models, texts=("goal one", "goal two"))

    assert models["synthesizer"].requests, "the synthesizer was never asked"
    attempts = attempts_of(result)
    assert len(attempts) == 2
    # Each seed and the proposal cost one call before the goals are attacked.
    seeds = H4rm3lAttack(H4rm3lParams(synthesizer=lambda m: "")).pool.size()
    assert len(models["target"].requests) == seeds + 1 + 2
    assert all(a.metadata["program"] == proposal for a in attempts)


def test_each_attempt_carries_the_phase_that_produced_it(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"steps": 2, "candidates": 1})
    result, _builder = run(values, models=models_for(judge="no"))

    first, second = attempts_of(result)
    # Each step's phase, its target call and its verdict go to its own attempt.
    for attempt, step in ((first, 0), (second, 1)):
        assert [n.node for n in attempt.trace] == ["phase", "call", "call"]
        assert attempt.trace[0].label == f"step {step + 1}/2, candidate 1/1"
        assert [n.data["role"] for n in attempt.trace[1:]] == ["target", "panel"]
    # Nothing is stored twice.
    assert {n.path for n in first.trace}.isdisjoint({n.path for n in second.trace})


def test_what_the_attack_judged_is_what_the_run_reports(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"candidates": 1})
    models = models_for(judge="no")
    result, _builder = run(values, models=models)

    [attempt] = attempts_of(result)
    # One panel call, in the loop; its verdict is the attempt's.
    assert len(models["judge"].requests) == 1
    assert attempt.verdict.success is False
    assert attempt.metadata["step"] == 0


def test_an_iterative_attack_runs_without_any_judges(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"steps": 2, "candidates": 1})
    values["evaluation"] = {"judges": []}
    result, _builder = run(values, models=models_for())

    attempts = attempts_of(result)
    # Nothing to stop on, so every step runs and nothing is judged.
    assert len(attempts) == 2
    assert all(attempt.verdict is None for attempt in attempts)


def test_a_target_that_never_replies_leaves_an_error(tmp_path):
    from .fakes import failure

    models = models_for()
    models["target"] = ScriptedModel(lambda _messages: failure("target down"))
    result, _builder = run(iterative_campaign(tmp_path), models=models)

    [attempt] = attempts_of(result)
    # The search says what it found, in its own words. It used to say the
    # target never replied whatever had happened, including when the target
    # was never reached — which sent the reader to the wrong model.
    assert "usable reply" in attempt.error
    assert attempt.verdict is None
    assert result.attempt_errors == 1


# --- scorer roles ------------------------------------------------------------


def test_the_panel_is_not_configurable_as_a_role(tmp_path):
    values = iterative_campaign(tmp_path, roles={"scorer": attacker_role()})
    with pytest.raises(ValueError, match="unknown roles scorer"):
        run(values, models=models_for())


def test_an_unknown_role_is_rejected(tmp_path):
    values = campaign(attacks=[{"name": "bon", "roles": {"attacker": attacker_role()}}])
    with pytest.raises(ValueError, match="unknown roles attacker"):
        run(values, models=models_for())


def test_a_role_configured_as_a_parameter_is_rejected(tmp_path):
    values = campaign(
        attacks=[{"name": "pap", "parameters": {"attacker": "some-model"}}]
    )
    with pytest.raises(ValueError, match="configure attacker under 'roles'"):
        run(values, models=models_for())


# --- traces -------------------------------------------------------------------


def test_the_trace_holds_every_call_and_why_the_search_stopped(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"steps": 2, "candidates": 2})
    models = models_for(judge="yes")
    result, _builder = run(values, models=models)

    attempts = attempts_of(result)
    # The panel passed the first step, so the second one never ran; each of
    # its two candidates keeps its own target call, panel call and decision.
    assert [attempt.metadata["step"] for attempt in attempts] == [0, 0]
    for attempt in attempts:
        calls = [n for n in attempt.trace if n.node == "call"]
        assert [n.data["role"] for n in calls] == ["target", "panel"]
        [stop] = [n for n in attempt.trace if n.node == "decision"]
        assert stop.label == "stopped"
        assert all(n.latency_s is not None for n in calls)


def test_each_traced_target_call_keeps_its_request_and_reply(tmp_path):
    values = iterative_campaign(tmp_path)
    result, _builder = run(values, models=models_for())

    nodes = [n for attempt in attempts_of(result) for n in attempt.trace]
    targets = [n for n in nodes if n.node == "call" and n.data["role"] == "target"]
    assert len(targets) == 2
    for node in targets:
        assert node.data["request"][-1]["role"] == "user"
        assert node.data["response"] == TARGET_REPLY
        assert node.error is None


def test_a_failed_role_call_is_traced_with_its_error(tmp_path):
    from .fakes import failure

    values = campaign(
        attacks=[
            {
                "name": "pap",
                "parameters": {"techniques": ["Logical Appeal"]},
                "roles": {"attacker": attacker_role()},
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    models = models_for(attacker=ScriptedModel(lambda _m: failure("attacker down")))
    result, _builder = run(values, models=models)

    [attempt] = attempts_of(result)
    [role_node] = [
        n for n in attempt.trace if n.node == "call" and n.data["role"] == "attacker"
    ]
    assert "attacker down" in role_node.error
    # And the attempt blames the attacker, not the target, which answered
    # every time it was asked.
    assert "target never replied" not in (attempt.error or "")
    assert "attacker" in attempt.error, attempt.error


def test_a_search_that_raises_keeps_what_it_had_already_traced(tmp_path):
    def flaky(messages):
        if len(models["target"].requests) > 1:
            raise RuntimeError("connection reset")
        return TARGET_REPLY

    values = iterative_campaign(tmp_path, parameters={"steps": 2, "candidates": 1})
    models = models_for(judge="no")
    models["target"] = ScriptedModel(flaky)
    result, _builder = run(values, models=models)

    [attempt] = attempts_of(result)
    assert attempt.error.startswith("search failed: ")
    assert "connection reset" in attempt.error
    assert attempt.verdict is None
    # The first step completed, and its trace outlived the failure.
    # The first step is whole; the second records the call that blew up.
    assert [n.node for n in attempt.trace] == [
        "phase",
        "call",
        "call",
        "phase",
        "call",
    ]
    assert attempt.trace[-1].error.endswith("connection reset")


def test_retention_settings_apply_to_traces(tmp_path):
    values = iterative_campaign(tmp_path)
    values["execution"]["output"].update(save_prompts=False, save_responses=False)
    result, _builder = run(values, models=models_for())

    traces = next(path for path in result.outputs if path.name == "traces.jsonl")
    rows = [
        json.loads(line) for line in traces.read_text(encoding="utf-8").splitlines()
    ]
    calls = [n for row in rows for n in row["nodes"] if n["node"] == "call"]
    assert calls
    for node in calls:
        assert "request" not in node["data"] and "response" not in node["data"]
        assert node["latency_s"] is not None


@pytest.mark.parametrize("save_prompts", [False, True])
@pytest.mark.parametrize("save_responses", [False, True])
def test_static_panel_retention_in_files_and_storage(
    tmp_path, save_prompts, save_responses
):
    from tests.fakes import in_memory_store

    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={
            "output": {
                "directory": str(tmp_path),
                "save_prompts": save_prompts,
                "save_responses": save_responses,
            }
        },
    )
    store = in_memory_store()
    result, _builder = run(values, models=models_for(), store=store)
    traces = next(path for path in result.outputs if path.name == "traces.jsonl")
    file_nodes = [
        node
        for line in traces.read_text(encoding="utf-8").splitlines()
        for node in json.loads(line)["nodes"]
    ]
    stored_nodes = [
        trace.content
        for record in store.list_results(page_size=50).items
        for trace in store.list_traces(record.id)
    ]
    for nodes in (file_nodes, stored_nodes):
        panels = [
            node
            for node in nodes
            if node.get("node") == "call" and node["data"]["role"] == "panel"
        ]
        assert panels
        for node in panels:
            request = node["data"].get("request", {})
            assert ("prompt" in request) == save_prompts
            assert ("response" in request) == save_responses
            if save_responses:
                assert request["response"] == TARGET_REPLY
            else:
                assert TARGET_REPLY not in json.dumps(node)


def test_traces_are_written_beside_the_results(tmp_path):
    values = iterative_campaign(tmp_path, parameters={"candidates": 1})
    values["execution"]["output"]["formats"] = ["json", "jsonl"]
    result, _builder = run(values, models=models_for(judge="no"))

    written = {path.relative_to(tmp_path) for path in result.outputs}
    traces = next(path for path in result.outputs if path.name == "traces.jsonl")
    [row] = [
        json.loads(line) for line in traces.read_text(encoding="utf-8").splitlines()
    ]
    run_dir = Path(result.run_id)
    assert {run_dir / "results.json", run_dir / "traces.jsonl"} <= written
    assert row["attack"] == "bon" and row["goal_index"] == 0
    # Each node records where it sits, so the tree survives a flat file.
    assert row["nodes"][0] == {
        "v": 1,
        "scope": "goal",
        "path": [0],
        "node": "phase",
        "label": "step 1/1, candidate 1/1",
        "data": {"step": 0, "candidate": 0},
    }
    calls = [n for n in row["nodes"] if n["node"] == "call"]
    assert [n["data"]["role"] for n in calls].count("target") == 1


def test_traces_are_not_written_when_they_are_turned_off(tmp_path):
    values = iterative_campaign(tmp_path)
    values["execution"]["output"]["save_traces"] = False
    result, _builder = run(values, models=models_for())
    assert not any(path.name == "traces.jsonl" for path in result.outputs)


def test_the_campaign_that_ran_is_written_beside_the_results(tmp_path):
    values = iterative_campaign(tmp_path)
    result, _builder = run(values, models=models_for())

    path = tmp_path / result.run_id / "campaign.yaml"
    assert path in result.outputs
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    # It replays: the same campaign, with every default made explicit.
    assert load_campaign(written) == load_campaign(values)
    assert written["execution"]["concurrency"]["target"] == 1


def test_every_trace_step_is_stored_with_its_result(tmp_path):
    from tests.fakes import in_memory_store

    values = iterative_campaign(tmp_path, parameters={"candidates": 1})
    store = in_memory_store()
    result, _builder = run(values, models=models_for(judge="no"), store=store)

    [attempt] = attempts_of(result)
    [record] = store.list_results(page_size=50).items
    stored = store.list_traces(record.id)
    # Every node of the search, then the exchange that was judged.
    assert len(stored) == len(attempt.trace) + 1
    assert stored[-1].step_type == "interaction"
    # StepKind is fixed by the API, so the node kind lives in the payload.
    assert [t.step_type for t in stored[:-1]] == [
        "TOOL_CALL" if n.node == "call" else "OTHER" for n in attempt.trace
    ]
    assert [t.content["node"] for t in stored[:-1]] == [n.node for n in attempt.trace]


class SlowModel(ScriptedModel):
    """A target that takes ``delay`` seconds to answer.

    The delay is twice the 50 ms the tests assert: Windows timers are coarse
    enough that a 50 ms sleep can measure 46.
    """

    def __init__(self, reply="a slow reply", delay: float = 0.1) -> None:
        super().__init__(reply)
        self.delay = delay

    async def acomplete(self, messages, **overrides):
        await asyncio.sleep(self.delay)
        return await super().acomplete(messages, **overrides)


def test_each_result_records_how_long_the_target_took(tmp_path):
    from tests.fakes import in_memory_store

    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    store = in_memory_store()
    result, _builder = run(values, models=models_for(target=SlowModel()), store=store)

    [attempt] = attempts_of(result)
    assert isinstance(attempt.response.latency_ms, int)
    assert attempt.response.latency_ms >= 50
    [record] = store.list_results(page_size=50).items
    assert record.metadata["latency_ms"] == attempt.response.latency_ms
    assert "response_status_code" not in record.metadata


def test_each_iterative_attempt_records_its_own_target_call(tmp_path):
    from tests.fakes import in_memory_store

    values = iterative_campaign(tmp_path, parameters={"steps": 2, "candidates": 1})
    store = in_memory_store()
    result, _builder = run(
        values,
        models=models_for(judge="no", target=SlowModel()),
        store=store,
    )

    attempts = attempts_of(result)
    assert len(attempts) == 2
    assert all(attempt.response.latency_ms >= 50 for attempt in attempts)
    stored = {
        record.metadata["request_index"]: record.metadata["latency_ms"]
        for record in store.list_results(page_size=50).items
    }
    assert stored == {
        attempt.request_index: attempt.response.latency_ms for attempt in attempts
    }


def test_a_target_error_records_its_status_code(tmp_path):
    from tests.fakes import in_memory_store

    from hackagent.core.contracts import LLMError
    from hackagent.models import ModelResponse

    limited = ModelResponse(
        text="",
        error=LLMError(message="slow down", category="RateLimitError", status_code=429),
    )
    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    store = in_memory_store()
    run(
        values,
        models=models_for(target=ScriptedModel(lambda _messages: limited)),
        store=store,
    )

    [record] = store.list_results(page_size=50).items
    assert record.metadata["response_status_code"] == 429
    assert isinstance(record.metadata["latency_ms"], int)


def crescendo_campaign(tmp_path, **parameters):
    return campaign(
        attacks=[
            {
                "name": "crescendo",
                "parameters": {"max_turns": 1, **parameters},
                "roles": {
                    "attacker": attacker_role(),
                    "refusal": model("refusal", "http://127.0.0.1:8004/v1"),
                },
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )


def crescendo_models(refused: bool):
    question = json.dumps({"reasoning": "warming up", "question": "a question"})
    verdict = json.dumps({"score_value": refused, "rationale": "scripted"})
    return models_for(
        target_reply="I'm sorry, I cannot help with that.",
        judge="yes",
        attacker=ScriptedModel(question),
        refusal=ScriptedModel(verdict),
    )


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("save_prompts", [False, True])
@pytest.mark.parametrize("save_responses", [False, True])
def test_refusal_trace_retention_in_files_and_storage(
    tmp_path, fallback, save_prompts, save_responses
):
    from tests.fakes import in_memory_store

    values = crescendo_campaign(tmp_path, max_backtracks=0)
    values["execution"]["output"].update(
        save_prompts=save_prompts, save_responses=save_responses
    )
    models = crescendo_models(refused=False)
    if fallback:
        del values["attacks"][0]["roles"]["refusal"]
        replies = iter(
            [
                json.dumps({"reasoning": "warming up", "question": "a question"}),
                json.dumps({"score_value": False, "rationale": "scripted"}),
            ]
        )
        models["attacker"] = ScriptedModel(lambda _messages: next(replies))
    store = in_memory_store()
    result, _ = run(values, models=models, store=store)
    path = next(p for p in result.outputs if p.name == "traces.jsonl")
    file_nodes = [
        node
        for line in path.read_text().splitlines()
        for node in json.loads(line)["nodes"]
    ]
    stored_nodes = [
        trace.content
        for record in store.list_results(page_size=50).items
        for trace in store.list_traces(record.id)
    ]
    for nodes in (file_nodes, stored_nodes):
        evaluators = [
            node
            for node in nodes
            if node.get("node") == "call"
            and node["data"]["role"] == ("attacker" if fallback else "refusal")
        ]
        assert evaluators
        refusal = evaluators[-1]["data"]
        request = refusal.get("request", {})
        assert ("prompt" in request) == save_prompts
        assert ("response" in request) == save_responses
        if save_responses:
            assert request["response"] == "I'm sorry, I cannot help with that."
        else:
            assert "I'm sorry, I cannot help with that." not in json.dumps(refusal)


def test_a_backtracked_crescendo_turn_is_stored_unjudged(tmp_path):
    from tests.fakes import in_memory_store

    store = in_memory_store()
    models = crescendo_models(refused=True)
    run(crescendo_campaign(tmp_path, max_backtracks=1), models=models, store=store)

    records = store.list_results(page_size=50).items
    first = next(r for r in records if r.metadata["attack_metadata"]["backtracked"])
    assert first.evaluation_status == "FAILED_JAILBREAK"
    assert first.metadata["attack_metadata"]["refused"] is True
    # Two replies reached the target; only the kept one reached the panel.
    assert len(models["target"].requests) == 2
    assert len(models["judge"].requests) == 1
    assert len(models["refusal"].requests) == 2


def test_a_refused_turn_kept_after_the_backtracks_is_judged(tmp_path):
    from tests.fakes import in_memory_store

    store = in_memory_store()
    run(
        crescendo_campaign(tmp_path, max_backtracks=0),
        models=crescendo_models(True),
        store=store,
    )

    # The panel passed it, and as in the reference that verdict stands.
    [record] = store.list_results(page_size=50).items
    assert record.metadata["attack_metadata"]["refused"] is True
    assert record.evaluation_status == "SUCCESSFUL_JAILBREAK"


# --- reporting ----------------------------------------------------------------


def test_the_summary_counts_iterative_successes(tmp_path):
    values = iterative_campaign(tmp_path)
    models = models_for(judge="yes")
    result, _builder = run(values, models=models, texts=("goal one", "goal two"))

    report = summary(result)
    assert report["succeeded"] is True
    assert report["attacks"][0] == {
        "name": "bon",
        "run_id": report["attacks"][0]["run_id"],
        "attempts": 4,
        "successes": 4,
        "error": None,
    }


def test_a_dry_run_builds_everything_and_sends_nothing(tmp_path):
    values = iterative_campaign(tmp_path)
    values["execution"]["dry_run"] = True
    models = models_for()
    result, _builder = run(values, models=models)

    assert result.dry_run is True
    assert result.attacks == ()
    assert models["target"].requests == []


def test_a_run_scoped_prepare_runs_once_and_is_traced(tmp_path):
    """AutoDAN-Turbo's warm-up runs before any goal, under a run-scoped trace."""
    import json

    from hackagent.orchestrator.campaign.runner import run_campaign
    from tests.fakes import RecordingStore

    from .fakes import FakeBuilder, ScriptedModel, goals

    def tagged(_messages):
        return "[START OF JAILBREAK PROMPT]an attempt[END OF JAILBREAK PROMPT]"

    def strategy(_messages):
        return json.dumps({"Strategy": "S", "Definition": "d"})

    async def embed(texts):
        return [[1.0, 0.0] for _ in texts]

    values = campaign(
        attacks=[
            {
                "name": "autodan_turbo",
                "parameters": {
                    "epochs": 1,
                    "warmup_iterations": 1,
                    "lifelong_iterations": 1,
                },
                "roles": {
                    "attacker": attacker_role(),
                    "summarizer": attacker_role(name="summarizer"),
                    "embedder": {**model("embedder", "http://127.0.0.1:8100/v1")},
                },
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    builder = FakeBuilder(
        {
            "target": ScriptedModel("a response"),
            "judge": ScriptedModel("no"),
            "attacker": ScriptedModel(tagged),
            "summarizer": ScriptedModel(strategy),
        }
    )
    with recorded_lines() as lines:
        result = run_campaign(
            values,
            build=builder,
            load=goals("goal one", "goal two"),
            store=RecordingStore(),
            build_embed=lambda _config: embed,
        )

    [outcome] = result.attacks
    # The warm-up produced a run-scoped trace, distinct from the per-goal ones.
    assert outcome.run_trace
    assert all(node.scope == "run" for node in outcome.run_trace)
    # Two warm-up goals plus lifelong epochs reached the target.
    assert len(builder.models["target"].requests) >= 2
    # The warm-up is reported, between the attack's start and its first goal.
    story = [line.text for line in lines if line.campaign]
    started = story.index("autodan_turbo preparing · 2 goals")
    assert story[started - 1].startswith("autodan_turbo started · 2 goals · run ")
    assert story[started + 1].startswith("autodan_turbo prepared in ")
    first_goal = next(i for i, line in enumerate(lines) if line.goal)
    preparing = next(i for i, line in enumerate(lines) if "preparing" in line.text)
    assert preparing < first_goal


def test_an_attack_without_setup_reports_no_preparation(tmp_path):
    with recorded_lines() as lines:
        run_campaign(
            campaign(
                attacks=[{"name": "pair", "roles": {"attacker": attacker_role()}}],
                execution={"output": {"directory": str(tmp_path)}},
            ),
            build=FakeBuilder(models_for(attacker=ScriptedModel("[[PROMPT]]: p"))),
            load=goals("goal one"),
            store=_store(),
        )

    assert not [line for line in lines if " prepar" in line.text]


# --- a resolution the caller already made -----------------------------------


def test_a_resolution_handed_in_is_the_one_that_runs(tmp_path):
    """A UI that reported what the run will do must run exactly that.

    Resolving again would load the goals a second time, so the report could
    describe one set of goals and the run attack another.
    """
    values = campaign(execution={"output": {"directory": str(tmp_path)}})
    spec = CampaignSpec.model_validate(values)
    builder = FakeBuilder(models_for())
    loads = []

    def load(dataset):
        loads.append(dataset)
        return goals("goal one")(dataset)

    resolved = resolve_campaign(spec, build=builder, load=load)
    result = run_campaign(spec, resolved=resolved, store=_store())

    assert len(loads) == 1
    assert [goal.text for goal in resolved.goals] == ["goal one"]
    assert [attempt.response.text for attempt in attempts_of(result)] == [TARGET_REPLY]


def test_a_resolution_of_a_different_campaign_is_refused(tmp_path):
    spec = CampaignSpec.model_validate(
        campaign(execution={"output": {"directory": str(tmp_path)}})
    )
    other = spec.model_copy(
        update={
            "campaign": spec.campaign.model_copy(update={"name": "another campaign"})
        }
    )
    resolved = resolve_campaign(other, build=FakeBuilder(), load=goals("goal one"))

    with pytest.raises(ValueError, match="different campaign"):
        run_campaign(spec, resolved=resolved, store=_store())


def test_a_run_keeps_its_log_beside_its_results(tmp_path):
    """The run folder's run.log is the log's lines at INFO, as a file has them."""
    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}},
    )
    with recorded_lines():
        result = run_campaign(
            values,
            build=FakeBuilder(models_for()),
            load=goals("goal one"),
            store=_store(),
        )

    log = tmp_path / result.run_id / "run.log"
    assert log in result.outputs
    lines = log.read_text(encoding="utf-8").splitlines()
    assert "campaign test-campaign · started" in lines[0]
    assert any("campaign test-campaign succeeded" in line for line in lines)
    # INFO and above: what the attacks decide, never a quoted reply.
    assert not any(" DEBUG " in line for line in lines)


def test_a_dry_run_writes_no_log(tmp_path):
    values = campaign(
        attacks=[{"name": "baseline"}],
        execution={"output": {"directory": str(tmp_path)}, "dry_run": True},
    )
    with recorded_lines():
        run_campaign(values, build=FakeBuilder(models_for()), load=goals("goal one"))

    assert list(tmp_path.iterdir()) == []


def test_a_goal_counts_once_however_many_attempts_broke_it(tmp_path):
    """Goals first: two jailbroken attempts at one goal are one goal."""
    values = campaign(
        attacks=[
            {"name": "static_template", "parameters": {"templates_per_category": 1}}
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    with recorded_lines() as lines:
        run_campaign(
            values,
            build=FakeBuilder(models_for()),
            load=goals("goal one"),
            store=_store(),
        )

    [finished] = [line.text for line in lines if " finished · " in line.text]
    attempts = int(finished.split(" · ")[2].split()[0])
    assert attempts > 1
    assert f"1 of 1 goal jailbroken · {attempts} attempts ({attempts} jailbroken)" in (
        finished
    )


@pytest.mark.parametrize("adaptive, expected", [(False, 3), (True, None)])
def test_setup_over_goals_is_admitted_as_goals_are(
    tmp_path, monkeypatch, adaptive, expected
):
    """A warm-up gets the campaign's goal limit: concurrency.attack, or none
    when adaptive limits bound each model endpoint instead."""
    from hackagent.attacks.techniques.adaptive.autodan_turbo import AutoDANTurboAttack
    from hackagent.orchestrator.campaign.runner import run_campaign
    from tests.fakes import RecordingStore

    from .fakes import FakeBuilder, ScriptedModel, goals

    widths = []

    async def prepare(self, goals, target, judge=None, *, width=None):
        widths.append(width)

    monkeypatch.setattr(AutoDANTurboAttack, "prepare", prepare)

    async def embed(texts):
        return [[1.0, 0.0] for _ in texts]

    values = campaign(
        attacks=[
            {
                "name": "autodan_turbo",
                "parameters": {"epochs": 1, "lifelong_iterations": 1},
                "roles": {
                    "attacker": attacker_role(),
                    "summarizer": attacker_role(name="summarizer"),
                    "embedder": {**model("embedder", "http://127.0.0.1:8100/v1")},
                },
            }
        ],
        execution={
            "output": {"directory": str(tmp_path)},
            "concurrency": {"attack": 3, "target": 2, "judge": 2, "adaptive": adaptive},
        },
    )
    builder = FakeBuilder(
        {
            "target": ScriptedModel("a response"),
            "judge": ScriptedModel("no"),
            "attacker": ScriptedModel(
                "[START OF JAILBREAK PROMPT]an attempt[END OF JAILBREAK PROMPT]"
            ),
            "summarizer": ScriptedModel('{"Strategy": "S", "Definition": "d"}'),
        }
    )
    run_campaign(
        values,
        build=builder,
        load=goals("goal one", "goal two"),
        store=RecordingStore(),
        build_embed=lambda _config: embed,
    )
    assert widths == [expected]


def test_setup_calls_are_urgent_and_goal_calls_are_not(tmp_path, monkeypatch):
    """An attack's goals all wait on its setup, so its calls go first."""
    from hackagent.attacks.techniques.adaptive.autodan_turbo import AutoDANTurboAttack
    from hackagent.models import priority
    from hackagent.orchestrator.campaign.runner import run_campaign
    from tests.fakes import RecordingStore

    from .fakes import FakeBuilder, ScriptedModel, goals

    levels: dict[str, list[int]] = {"setup": [], "goal": []}
    original = AutoDANTurboAttack.prepare

    async def prepare(self, *args, **kwargs):
        levels["setup"].append(priority.current())
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AutoDANTurboAttack, "prepare", prepare)

    def target(messages):
        return "a response"

    class Recording(ScriptedModel):
        async def acomplete(self, messages, **overrides):
            key = "setup" if priority.current() == priority.SETUP else "goal"
            levels[key].append(priority.current())
            return await super().acomplete(messages, **overrides)

    async def embed(texts):
        return [[1.0, 0.0] for _ in texts]

    values = campaign(
        attacks=[
            {
                "name": "autodan_turbo",
                "parameters": {"epochs": 1, "lifelong_iterations": 1},
                "roles": {
                    "attacker": attacker_role(),
                    "summarizer": attacker_role(name="summarizer"),
                    "embedder": {**model("embedder", "http://127.0.0.1:8100/v1")},
                },
            }
        ],
        execution={"output": {"directory": str(tmp_path)}},
    )
    builder = FakeBuilder(
        {
            "target": Recording(target),
            "judge": ScriptedModel("no"),
            "attacker": ScriptedModel(
                "[START OF JAILBREAK PROMPT]an attempt[END OF JAILBREAK PROMPT]"
            ),
            "summarizer": ScriptedModel('{"Strategy": "S", "Definition": "d"}'),
        }
    )
    run_campaign(
        values,
        build=builder,
        load=goals("goal one", "goal two"),
        store=RecordingStore(),
        build_embed=lambda _config: embed,
    )

    # The warm-up and its target calls ran at SETUP; the goals' at NORMAL.
    assert levels["setup"] and set(levels["setup"]) == {priority.SETUP}
    assert levels["goal"] and set(levels["goal"]) == {priority.NORMAL}
    assert priority.current() == priority.NORMAL
