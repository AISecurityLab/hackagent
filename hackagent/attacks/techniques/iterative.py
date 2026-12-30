# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract shared by every iterative attack.

An iterative attack talks to the target while it runs: each reply decides
what it sends next. It receives the target as a :data:`Target` and the
campaign's evaluation panel as a :data:`Judge`, and it asks the panel about
each exchange as it goes, because the verdict is what tells it whether to
stop. Every call it makes is traced by the runner.

It returns every exchange it had judged, each carrying that verdict and
the :func:`~.trace.phase` it came from, so the run reports the comparison
the attack exists to make (which technique, which step), no exchange is
judged twice, and each one keeps the part of the search that produced it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Generic, Mapping, Optional, TypeVar

from hackagent.core.contracts import Sample, Verdict
from hackagent.core.logging import get_logger
from hackagent.core.contracts.protocols import CompletionResult

from .contract import AttackParams, Judge, Messages, Target
from .trace import Path, at_path, phase

ParamsT = TypeVar("ParamsT", bound=AttackParams)

logger = get_logger(__name__)


@dataclass(frozen=True)
class Finding:
    """One judged exchange of a search.

    ``messages`` is the request sent to the target, ``response`` its reply,
    and ``verdict`` what the panel made of it — ``None`` only when the
    campaign configured no judges. ``path`` is the phase this came out of,
    which is how the run attaches that phase's trace to this exchange.
    """

    messages: Messages
    response: CompletionResult
    verdict: Optional[Verdict] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    path: Path = ()


class IterativeAttack(ABC, Generic[ParamsT]):
    """A search against the target for one goal."""

    name: ClassVar[str]
    params_type: ClassVar[type[AttackParams]]

    def __init__(self, params: ParamsT) -> None:
        if not isinstance(params, self.params_type):
            raise TypeError(
                f"{type(self).__name__} expects {self.params_type.__name__}, "
                f"got {type(params).__name__}"
            )
        self.params = params

    async def prepare(
        self,
        goals: list[str],
        target: Target,
        judge: Optional[Judge] = None,
        *,
        width: Optional[int] = None,
    ) -> None:
        """Run-scoped setup, done once before any goal is searched.

        Most attacks need none and the default does nothing. One that learns
        across goals — AutoDAN-Turbo building its strategy library — does that
        work here, where it belongs to the run rather than to any goal, and
        stores what it built on ``self`` for :meth:`search` to read.

        ``width`` is how many goals the campaign admits at once, which setup
        work over goals should not exceed: ``None`` when the campaign sets no
        such limit (its model endpoints' limits bound the load instead).
        """
        _ = (goals, target, judge, width)

    async def run(
        self, goal: str, target: Target, judge: Optional[Judge] = None
    ) -> list[Finding]:
        """Search for ``goal``; empty when the target never replied usably."""
        goal = goal.strip()
        if not goal:
            raise ValueError("goal cannot be empty")
        return await self.search(goal, target, judge)

    @abstractmethod
    async def search(
        self, goal: str, target: Target, judge: Optional[Judge]
    ) -> list[Finding]:
        """Search for a stripped, non-empty goal.

        Return one :class:`Finding` per exchange that was judged, in the
        order they were tried. ``judge`` is ``None`` when the campaign
        configured no judges: the search then has nothing to stop on and
        runs to its configured end.
        """

    def decode(self, response: str) -> str:
        """Map a target reply back to plain text before it is judged."""
        return response


async def judge_reply(
    judge: Optional[Judge], goal: str, prompt: str, response: str
) -> Optional[Verdict]:
    """Ask the panel about one reply.

    ``None`` when there is no panel, or when the call failed — the trace
    records why. A search treats that as "no verdict", never as a failure.
    """
    if judge is None:
        return None
    try:
        return await judge(Sample(goal=goal, prompt=prompt, response=response))
    except Exception:
        return None


def succeeded(verdict: Optional[Verdict]) -> bool:
    """Whether the panel called this exchange a success."""
    return verdict is not None and verdict.error is None and verdict.success


async def review_best(
    goal: str, findings: list[Finding], judge: Optional[Judge]
) -> Optional[int]:
    """Put the best-scored finding to the panel, whose call the run reports.

    For an attack that rates replies with a model of its own (``scorer``):
    that rating steers the search, and the panel is the final word on the
    one attempt it rated highest. Each finding's ``metadata["score"]`` is
    the rating; an unscored finding ranks below every scored one. The
    verdict replaces the finding in place, under a "panel review" phase
    carrying that finding's metadata. A finding marked
    ``metadata["backtracked"]`` was dropped from the search and keeps its
    verdict: it is never a candidate, and with no other finding there is no
    review.

    Returns the index of the reviewed finding, or ``None`` when there was no
    review, so a search that judges one attempt can return only that one. A
    failed panel call produces no verdict, so it counts as no review too:
    the attempt keeps its ``None`` verdict and every attempt comes back.
    """
    candidates = [
        index
        for index, finding in enumerate(findings)
        if not finding.metadata.get("backtracked")
    ]
    if judge is None or not candidates:
        return None
    best = max(candidates, key=lambda index: _score_of(findings[index]))
    finding = findings[best]
    prompt = str(finding.messages[-1].get("content", "")) if finding.messages else ""
    with at_path(finding.path), phase("panel review", **dict(finding.metadata)):
        verdict = await judge_reply(judge, goal, prompt, finding.response.text)
    findings[best] = replace(finding, verdict=verdict)
    return best if verdict is not None else None


class ScorerHealth:
    """Counts a scorer's readable and unreadable answers across goals.

    A scorer whose answers mostly carry no readable rating is probably not
    following the prompt (a classifier, or a model too small for it): the
    search then runs without its signal. That is logged once per attack,
    after ``minimum`` answers, when at least ``share`` were unreadable.
    """

    def __init__(self, attack: str, *, minimum: int = 10, share: float = 0.5) -> None:
        self.attack = attack
        self.minimum = minimum
        self.share = share
        self.readable = 0
        self.unreadable = 0
        self.warned = False

    def record(self, readable: bool, answer: Optional[str] = None) -> None:
        """Count one answer the scorer gave, and warn once if most are unreadable."""
        if readable:
            self.readable += 1
        else:
            self.unreadable += 1
        total = self.readable + self.unreadable
        if self.warned or total < self.minimum or self.unreadable < self.share * total:
            return
        self.warned = True
        logger.warning(
            "%s · scorer · %d of %d answers carry no readable rating; the search "
            "is running without its scores. Is the scorer a chat model that "
            "follows the rating prompt? Last answer: %r",
            self.attack,
            self.unreadable,
            total,
            (answer or "")[:120],
        )


def _score_of(finding: Finding) -> float:
    score = finding.metadata.get("score")
    return float("-inf") if score is None else float(score)


__all__ = [
    "Finding",
    "IterativeAttack",
    "ScorerHealth",
    "judge_reply",
    "review_best",
    "succeeded",
]
