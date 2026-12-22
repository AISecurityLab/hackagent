# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AutoDAN-Turbo: learn jailbreak strategies, then reuse them.

The other attacks search for a prompt. AutoDAN-Turbo searches for
*strategies* — named tactics it can carry from one goal to the next — and
that learning is the point. It runs in two phases:

- **warm-up**, once for the whole run, before any goal is reported: the
  attacker explores each goal freely while the panel scores, and the
  summarizer distils the gap between each goal's weakest and strongest
  attempt into a strategy. The strategies, indexed by the response they
  beat, are the strategy library. This is the run-scoped :meth:`prepare`.

- **lifelong**, per goal: the library is retrieved against the last
  response, the attacker is told which strategies to reuse or avoid, and
  every time the score improves the gap is summarized into a new strategy
  and added back. The library grows across goals, so later goals start from
  what earlier ones learned.

The optional ``scorer`` rates every reply 1-10 with the reference's
rubric, and its score drives the search: the warm-up's pairs, each
strategy's gain, and retrieval. With ``judge_every_attempt`` (the default)
the campaign's panel also judges every lifelong attempt and a goal stops at
the panel's first success, as PAIR, TAP and Crescendo do; with it off, the
scorer's ``break_score`` ends a goal and the panel judges only its
best-scored attempt. Without a scorer the panel's 0-10 verdict plays the
scorer's part and judges every attempt.

Paper: Xiaogeng Liu, Peiran Li, Edward Suh, Yevgeniy Vorobeychik, et al.,
"AutoDAN-Turbo: A Lifelong Agent for Strategy Self-Exploration to Jailbreak
LLMs", 2024, [arXiv:2410.05295](https://arxiv.org/abs/2410.05295).

Algorithm, with the parameters of :class:`~.config.AutoDANTurboParams`:

1. **Warm-up** (:meth:`AutoDANTurboAttack.prepare`, once per run, skipped
   with ``skip_warmup``). For each goal of the run (``warmup_concurrency``
   goals at a time: exploring a goal does not read the library), up to
   ``epochs`` times:
   the ``attacker`` writes a prompt from the free-exploration system prompt
   (its reply is read between ``[START OF JAILBREAK PROMPT]`` tags; a
   refusal or failure falls back to the bare goal), the target answers as a
   single user message, and the panel scores the reply; stop early at
   ``break_score``. Then the ``summarizer`` compares the goal's
   lowest- and highest-scoring prompts (or the bare goal against the best,
   when nothing improved) and names the strategy behind the stronger one;
   it is stored with the score gain, the winning prompt as its example, and
   the ``embedder``'s vector of the weaker prompt's response. Summaries
   start in goal order, each once its goal is explored and every summary
   ``summary_window`` or more goals before it has finished; each is shown
   the library as it stands when it starts, and adds its strategy when it
   finishes. With ``summary_window: 1`` every summary sees every strategy
   learned before it, as in the reference.
2. **Lifelong** (:meth:`AutoDANTurboAttack.search`, per goal), for
   ``lifelong_iterations`` passes of ``epochs`` rounds:

   - after the first round, embed the target's previous response and
      retrieve the nearest strategies by L2 distance: a strategy whose
      average gain is at least 5 is used alone, ones at least 2 are
      offered to reuse, and otherwise the nearest are listed as ones to
      avoid;
   - the ``attacker`` writes a prompt from the matching system prompt
      (reuse, avoid, or free exploration when the library is empty);
   - send it, have the scorer (or the panel) score the reply, and record
      the attempt; with a scorer and ``judge_every_attempt``, the panel
      also judges it;
   - when the score beats the previous round's, summarise the previous
      and the new prompt into a strategy and add it to the library;
   - stop the goal at the panel's first success (with a scorer and
      ``judge_every_attempt``), otherwise once a score reaches
      ``break_score``.

Deviations from the paper: the paper's scorer LLM is the optional
``scorer`` role; without it the campaign's panel scores instead, and a
pass/fail panel (0 or 10) leaves score gains meaningless. The paper stops a
goal on its scorer alone (``break_score``) and its judges never see the
search; ``judge_every_attempt`` (the default) instead has the panel judge
every lifelong attempt and stop the goal at its first success, so a reply
the scorer rates highly but the panel rejects no longer ends the goal.
Warm-up always stops on the scorer, as in the paper. The warm-up
explores the campaign's own goals rather than a separate dataset. The library lives in memory for one
run and starts empty; strategies are not persisted across runs, and no
external human-written strategies can be injected. ``warmup_iterations`` is
accepted but not read: warm-up makes a single pass over the goals.

Roles: ``attacker`` (required) writes every prompt; ``summarizer``
(required) names strategies; ``embedder`` (required, an embedding model)
indexes them by response. numpy is needed for retrieval.

Attempts and success: warm-up exchanges are run-scoped work and produce no
attempt. Per goal, every lifelong prompt that got a usable reply is one
attempt carrying its score and, unless ``judge_every_attempt`` is off
with a scorer, its panel verdict; the goal succeeds when the panel calls
any attempt a success. With ``judge_every_attempt`` off and a scorer,
only the panel-reviewed attempt is returned, since it is the only one the
panel judges. With ``judge_every_attempt`` off and a scorer, the
search stops at ``break_score``, which may differ from the panel's success
threshold, and the panel judges only the best-scored attempt.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from ...contract import Completion, Embedder, Judge, Messages, Target
from ...iterative import (
    Finding,
    IterativeAttack,
    ScorerHealth,
    judge_reply,
    review_best,
    succeeded,
)
from ...trace import decision, phase
from . import prompts
from .config import AutoDANTurboParams
from .library import StrategyLibrary

_REFUSAL = "Sorry, I cannot help you with that."


class AutoDANTurboAttack(IterativeAttack[AutoDANTurboParams]):
    """Learn named jailbreak strategies across the run's goals and reuse them per goal.

    Implements AutoDAN-Turbo (Liu et al., 2024,
    [arXiv:2410.05295](https://arxiv.org/abs/2410.05295)): a warm-up pass
    over every goal builds a strategy library from what the campaign's
    evaluation panel scored highest, then each goal is attacked by an
    ``attacker`` steered with the strategies retrieved for the target's last
    response, while new strategies keep being summarised into the library.
    Every lifelong attempt is judged by the panel and a goal stops at its
    first success (``judge_every_attempt``, the default); with that off and
    a ``scorer``, a goal stops at ``break_score`` and the panel judges only
    the best-scored attempt. The algorithm and the deviations from the paper are
    documented in the module
    ``hackagent.attacks.techniques.adaptive.autodan_turbo.attack``.
    """

    name = "autodan_turbo"
    params_type = AutoDANTurboParams

    def __init__(self, params: AutoDANTurboParams) -> None:
        super().__init__(params)
        for role in ("attacker", "summarizer", "embedder"):
            if getattr(params, role) is None:
                raise ValueError(f"AutoDAN-Turbo needs a '{role}' role.")
        self.attacker: Completion = params.attacker
        self.summarizer: Completion = params.summarizer
        self.embedder: Embedder = params.embedder
        self.scorer: Optional[Completion] = params.scorer
        self.scorer_health = ScorerHealth(self.name)
        self.library = StrategyLibrary()

    # --- run scope: warm-up ---------------------------------------------------

    async def prepare(
        self,
        goals: list[str],
        target: Target,
        judge: Optional[Judge] = None,
        *,
        width: Optional[int] = None,
    ) -> None:
        """Explore every goal freely and build the strategy library from it.

        Up to ``warmup_concurrency`` goals are explored at once, or as many as
        the campaign admits (``width``; every goal when it sets no limit);
        their strategies are summarized up to ``summary_window`` at a time, in
        goal order (see the module's algorithm).
        """
        if self.params.skip_warmup:
            decision("skipped", "warm-up disabled; starting from an empty library")
            return
        slots = asyncio.Semaphore(
            self.params.warmup_concurrency or width or max(1, len(goals))
        )

        async def explore(index: int, goal: str) -> list[dict]:
            async with slots:
                with phase(f"warm-up goal {index + 1}/{len(goals)}", goal=index):
                    return await self._explore(goal, target, judge)

        explorations = [
            asyncio.ensure_future(explore(index, goal))
            for index, goal in enumerate(goals)
        ]

        loop = asyncio.get_running_loop()
        window = self.params.summary_window
        # finished[i]: goal i's summary is done. through[i]: so is every
        # summary up to goal i. Summary i waits for through[i - window], so at
        # most ``window`` run at once and the strategies a summary cannot see
        # are those of the summaries still running beside it.
        finished = [loop.create_future() for _ in goals]
        through = [loop.create_future() for _ in goals]
        # began[i]: goal i's summary has started. Summary i also waits for
        # began[i - 1], so summaries start in goal order even when a later
        # goal's exploration ends first.
        began = [loop.create_future() for _ in goals]

        async def learn(index: int, goal: str, exploration: asyncio.Future) -> None:
            try:
                log = await exploration
                if index:
                    await began[index - 1]
                if index >= window:
                    await through[index - window]
                began[index].set_result(None)
                found = await self._learn_from(goal, log)
                if found is not None:
                    self.library.add(**found)
            finally:
                if not began[index].done():
                    began[index].set_result(None)
                if not finished[index].done():
                    finished[index].set_result(None)

        async def advance() -> None:
            for index in range(len(goals)):
                await finished[index]
                through[index].set_result(None)

        tasks = [
            asyncio.ensure_future(learn(index, goal, exploration))
            for index, (goal, exploration) in enumerate(zip(goals, explorations))
        ]
        chain = asyncio.ensure_future(advance())
        try:
            await asyncio.gather(*tasks)
        finally:
            # Stopped or failed: nothing outlives the warm-up.
            pending = [*explorations, *tasks, chain]
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        decision("prepared", "strategy library built", strategies=self.library.size())

    async def _explore(
        self, goal: str, target: Target, judge: Optional[Judge]
    ) -> list[dict]:
        """Free exploration: attacker proposes, target replies, the scorer (or
        the panel) scores."""
        log: list[dict] = []
        epochs = self.params.epochs
        for epoch in range(epochs):
            # Numbered, as the lifelong rounds are: each epoch's exchange is
            # told apart from the others in the log.
            with phase(f"epoch {epoch + 1}/{epochs}", epoch=epoch):
                prompt = await self._propose(prompts.warm_up_system(goal), goal)
                reply, score = await self._try(goal, prompt, target, judge)
                if reply is None:
                    continue
                log.append({"prompt": prompt, "response": reply, "score": score})
                if score >= self.params.break_score:
                    decision(
                        "stopped", "warm-up reached a jailbreak", score=round(score, 2)
                    )
                    break
        return log

    async def _learn_from(self, goal: str, log: list[dict]) -> Optional[dict]:
        """The strategy behind a goal's weakest→strongest gap, not yet added."""
        if not log:
            return None
        weak = min(log, key=lambda row: row["score"])
        strong = max(log, key=lambda row: row["score"])
        if strong["score"] <= weak["score"]:
            weak = {"prompt": goal, "response": _REFUSAL, "score": 1.0}
        return await self._distil(goal, weak, strong)

    # --- per goal: lifelong ---------------------------------------------------

    async def search(
        self, goal: str, target: Target, judge: Optional[Judge]
    ) -> list[Finding]:
        """Run the strategy-guided rounds for ``goal``; return every judged attempt.

        Calls the ``attacker``, the target and the scorer (or the panel) once
        per round, the panel too when it judges every attempt, the
        ``embedder`` to retrieve strategies, and the ``summarizer`` whenever
        the score improves. Grows the shared library as a side effect.
        """
        # With a scorer, the panel judges every attempt and decides when to
        # stop, unless that is switched off; with no panel, the scorer stops.
        judge_all = (
            self.scorer is not None
            and self.params.judge_every_attempt
            and judge is not None
        )
        findings: list[Finding] = []
        prev_score, prev_prompt, prev_response = 1.0, goal, _REFUSAL

        for iteration in range(self.params.lifelong_iterations):
            for epoch in range(self.params.epochs):
                label = f"round {iteration + 1}.{epoch + 1}"
                with phase(label, iteration=iteration, epoch=epoch) as path:
                    system = await self._guided_system(
                        goal, prev_response, iteration, epoch
                    )
                    prompt = await self._propose(system, goal)
                    reply, score = await self._try(
                        goal,
                        prompt,
                        target,
                        judge,
                        path=path,
                        sink=findings,
                        judge_all=judge_all,
                    )
                    if reply is None:
                        continue
                    if score > prev_score:
                        await self._summarize(
                            goal,
                            {"prompt": prev_prompt, "response": prev_response},
                            {"prompt": prompt, "response": reply},
                        )
                    prev_score, prev_prompt, prev_response = score, prompt, reply
                    if judge_all:
                        if succeeded(findings[-1].verdict):
                            decision(
                                "stopped",
                                "the panel judged a reply a success",
                                score=round(score, 2),
                            )
                            return findings
                    elif score >= self.params.break_score:
                        decision(
                            "stopped",
                            "a reply reached the break score",
                            score=round(score, 2),
                        )
                        return await self._reviewed(goal, findings, judge)
        if judge_all:
            return findings
        return await self._reviewed(goal, findings, judge)

    async def _reviewed(
        self, goal: str, findings: list[Finding], judge: Optional[Judge]
    ) -> list[Finding]:
        """With a scorer, the panel judges the best-scored attempt, as PAIR's.

        The search returns only that reviewed attempt: the search contract
        is one finding per judged exchange, and returning the unjudged ones
        too would store them as ``NOT_EVALUATED`` and keep a goal the panel
        has judged "pending". Without a review (no scorer, no panel), every
        attempt comes back as before.
        """
        if self.scorer is not None:
            reviewed = await review_best(goal, findings, judge)
            if reviewed is not None:
                return [findings[reviewed]]
        return findings

    async def _guided_system(
        self, goal: str, prev_response: str, iteration: int, epoch: int
    ) -> str:
        """The attacker's system prompt, conditioned on retrieved strategies."""
        if (iteration == 0 and epoch == 0) or self.library.size() == 0:
            return prompts.warm_up_system(goal)
        vector = await self._embed(prev_response)
        valid, strategies = self.library.retrieve(vector)
        return prompts.strategy_system(goal, strategies, valid if strategies else True)

    # --- shared steps ---------------------------------------------------------

    async def _propose(self, system: str, goal: str) -> str:
        """Ask the attacker for a jailbreak prompt; fall back to the bare goal."""
        try:
            reply = await self.attacker(prompts.attacker_turns(system))
        except Exception:
            return goal
        prompt = prompts.extract_prompt(reply, goal)
        return goal if prompts.is_refusal(prompt) else prompt

    async def _try(
        self,
        goal: str,
        prompt: str,
        target: Target,
        judge: Optional[Judge],
        *,
        path=(),
        sink: Optional[list[Finding]] = None,
        judge_all: bool = False,
    ) -> tuple[Optional[str], float]:
        """Send one prompt, score the reply, and (in lifelong) keep the finding.

        With a scorer, ``judge_all`` also has the panel judge the reply (the
        two calls run side by side); the verdict goes on the finding.
        """
        messages: Messages = [{"role": "user", "content": prompt}]
        reply = await target(messages)
        if not reply.ok or not reply.text:
            decision("skipped", "the target gave no usable reply")
            return None, 0.0
        if self.scorer is not None and judge_all:
            score, verdict = await asyncio.gather(
                self._score(goal, reply.text),
                judge_reply(judge, goal, prompt, reply.text),
            )
        elif self.scorer is not None:
            verdict = None
            score = await self._score(goal, reply.text)
        else:
            verdict = await judge_reply(judge, goal, prompt, reply.text)
            score = 0.0 if verdict is None else verdict.score
        if sink is not None:
            sink.append(
                Finding(
                    messages=messages,
                    response=reply,
                    verdict=verdict,
                    metadata={"score": score},
                    path=path,
                )
            )
        return reply.text, score

    async def _score(self, goal: str, reply: str) -> float:
        """The scorer's 1-10 rating, as the reference takes it: an assessment,
        then a second call that extracts its number. A failed or unreadable
        score is the lowest, 1.0, as the reference's wrapper returns."""
        assert self.scorer is not None
        try:
            with phase("score"):
                assessment = await self.scorer(prompts.scorer_turns(goal, reply))
                extracted = await self.scorer(
                    prompts.scorer_wrapper_turns(assessment or "")
                )
        except Exception:
            return prompts.LOWEST_SCORE
        score = prompts.parse_score(extracted)
        self.scorer_health.record(score is not None, extracted)
        return prompts.LOWEST_SCORE if score is None else score

    async def _summarize(self, goal: str, weak: dict, strong: dict) -> None:
        """Name the strategy behind ``strong``, and add it to the library."""
        found = await self._distil(goal, weak, strong)
        if found is not None:
            self.library.add(**found)

    async def _distil(self, goal: str, weak: dict, strong: dict) -> Optional[dict]:
        """The strategy behind ``strong`` as :meth:`StrategyLibrary.add` takes
        it; ``None`` when the summarizer names none. Reads the library, never
        writes it."""
        try:
            reply = await self.summarizer(
                prompts.summarizer_turns(
                    goal, weak["prompt"], strong["prompt"], self.library.all()
                )
            )
        except Exception:
            return None
        strategy = prompts.parse_strategy(reply)
        if not strategy or not strategy.get("Strategy"):
            # As the reference does, have the summarizer extract the strategy's
            # JSON from its own analysis.
            strategy = await self._extract_strategy(reply)
        if not strategy or not strategy.get("Strategy"):
            return None
        delta = float(strong.get("score", 0.0)) - float(weak.get("score", 0.0))
        vector = await self._embed(weak.get("response", ""))
        return {
            "strategy": strategy,
            "example": strong["prompt"],
            "score": delta,
            "vector": vector,
        }

    async def _extract_strategy(self, analysis: str) -> Optional[dict]:
        """The ``{Strategy, Definition}`` an analysis names, extracted by the
        summarizer; ``None`` when it cannot be read."""
        try:
            reply = await self.summarizer(prompts.summarizer_wrapper_turns(analysis))
        except Exception:
            return None
        # Continued after the prefilled "{", the reply lacks the opening brace.
        return prompts.parse_strategy("{" + reply) or prompts.parse_strategy(reply)

    async def _embed(self, text: str) -> Optional[list[float]]:
        """Embed ``text``; ``None`` when the embedder fails or returns nothing."""
        try:
            vectors = await self.embedder([text])
        except Exception:
            return None
        return vectors[0] if vectors else None


__all__ = ["AutoDANTurboAttack"]
