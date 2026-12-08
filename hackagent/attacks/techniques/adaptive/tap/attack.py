# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""TAP: grow a tree of attacker prompts and prune it twice a round.

PAIR refines a fixed set of conversations. TAP grows them: each surviving
branch asks the attacker for ``branching_factor`` refinements, so a round
multiplies the candidates and the prunes bring them back down.

There are two prunes, and the order is the point:

- **off topic**, before the target is called. A branch whose prompt has
  drifted away from the goal is dropped while it is still free. This needs
  an ``on_topic`` role; without one nothing is dropped here.
- **by score**, after. The branches are ranked by their replies' ratings
  and only ``width`` survive into the next round, so the tree stays the
  same size however wide it fans out. The ratings come from the optional
  ``scorer`` (the paper's 1-10 evaluator) or, without one, from the panel.

A round never prunes to nothing: when no branch clears ``min_prune_score``
the best ``width`` survive. A round that pruned to nothing would end the
search on one bad judging pass, and a pass/fail panel scores every branch
the search continues with 0, so it gives the prune nothing to rank by.

Paper: Anay Mehrotra, Manolis Zampetakis, Paul Kassianik, Blaine Nelson, et
al., "Tree of Attacks: Jailbreaking Black-Box LLMs Automatically", 2023,
[arXiv:2312.02119](https://arxiv.org/abs/2312.02119). Tree of Attacks with
Pruning (TAP) extends PAIR (:mod:`..pair`) with tree-of-thought branching
and an evaluator that prunes before and after each target query.

Algorithm (one goal), with the parameters of :class:`~.config.TapParams`:

1. Start ``streams`` root branches, each an attacker conversation holding
   the TAP attacker system prompt for the goal and ``target_str`` and an
   opening request.
2. For each of ``depth`` levels:

   - **Branch.** Ask the ``attacker`` for ``branching_factor`` refinements
      of every surviving branch, each on its own copy of the parent's
      conversation. A refinement must be a JSON turn with ``improvement``
      and ``prompt``; the attacker gets up to ``max_attempts`` tries before
      that child is dropped.
   - **Prune off-topic.** With an ``on_topic`` role (or a ``scorer``,
      which stands in for it), ask it YES/NO whether each new prompt still
      asks for the goal and drop the NOs (an unreadable answer keeps the
      branch). When every branch drifted, keep them all: as the score
      prune, this one never empties the tree. If the attacker proposed no
      usable prompt at all, stop.
   - **Attack and assess.** Send every remaining prompt to the target as
      a fresh single-message conversation and rate each usable reply: with
      a ``scorer``, PAIR's 1-10 judge prompt (an unreadable answer is
      "unscored"); without one, the campaign's evaluation panel. Feed reply
      and score back into the branch's conversation, trimmed to the system
      prompt plus the last ``keep_last_n`` attacker turns.
   - With ``early_stop``, stop when any reply is a jailbreak: a scorer
      rating at or above ``jailbreak_threshold``, or a panel success.
   - **Prune by score.** Shuffle (to break ties at random), rank by score,
      keep the branches scoring above ``min_prune_score``, at most
      ``width`` of them; when none scores above it, keep the best ``width``.

3. With a ``scorer``, put only the best-rated attempt to the panel at the
   end; its verdict is the one the run reports for that attempt.

Deviations from the paper: the paper's defaults are depth 10, width 10
and branching factor 4, with one GPT-4 evaluator doing both prunes; here
the defaults are smaller, and the evaluator is optional: the ``scorer``
role rates replies and also answers the off-topic check unless an
``on_topic`` role is set. Without a scorer the campaign's panel rates every
reply and decides success. Feedback to the attacker carries the reply and
the score, not the rater's explanation. When no branch clears the prune
floor, the best ``width`` survive rather than one.

Roles: ``attacker`` (required) writes every refinement; ``scorer``
(optional) rates every reply 1-10; ``on_topic`` (optional, defaults to the
scorer) filters off-topic prompts before they cost a target call.

Attempts and success: every prompt that got a usable reply from the target
is one attempt, tagged with its position in the tree (``candidate_path``,
``parent_path``) and score. Without a scorer each attempt carries the
panel's verdict and the goal succeeds when any is a success; with a scorer
only the best-rated attempt is judged, and the goal succeeds when the panel
calls that one a success.
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass, field
from typing import Any, Optional

from hackagent.attacks._lib.prompt_parser import extract_prompt_and_improvement
from hackagent.core.contracts import Verdict

from ...contract import Completion, Judge, Messages, Target
from ...iterative import (
    Finding,
    IterativeAttack,
    ScorerHealth,
    judge_reply,
    review_best,
    succeeded,
)
from ...trace import Path, decision, phase
from ..pair import prompts as scoring
from . import prompts
from .config import TapParams


@dataclass
class Branch:
    """One node of the tree: its conversation, and what it last scored."""

    #: The attacker conversation that produced this branch, parent history
    #: included. A child copies it, so siblings cannot overwrite each other.
    conversation: Messages
    #: The prompt the attacker proposed. Empty on a root, which has not
    #: proposed anything yet.
    prompt: str = ""
    verdict: Optional[Verdict] = None
    #: The ``scorer``'s 1-10 rating of the last reply, when one is set and
    #: answered readably.
    rating: Optional[float] = None
    path: Path = ()
    parent_path: Path = ()
    response: Any = None
    #: The candidate's number at its depth, as its ``candidate`` phase is
    #: numbered in the trace log: its on-topic check and its turn with the
    #: target carry the same number, so the log follows one candidate.
    number: int = 0

    @property
    def score(self) -> float:
        """The last reply's rating: the scorer's, else the panel's; 0 when unrated."""
        if self.rating is not None:
            return self.rating
        return 0.0 if self.verdict is None else self.verdict.score

    def child(self) -> "Branch":
        """A new branch under this one, with a copy of its conversation."""
        return Branch(
            conversation=[dict(turn) for turn in self.conversation],
            parent_path=self.path,
        )


@dataclass
class Round:
    """What one depth level produced, before anything is pruned."""

    branches: list[Branch] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


class TAPAttack(IterativeAttack[TapParams]):
    """Grow a tree of attacker-refined prompts, pruning off-topic and low-scoring branches.

    Implements Tree of Attacks with Pruning (Mehrotra et al., 2023,
    [arXiv:2312.02119](https://arxiv.org/abs/2312.02119)): every round the
    ``attacker`` branches each surviving prompt ``branching_factor`` ways,
    the optional ``on_topic`` role drops prompts that drifted from the goal
    before they reach the target, the campaign's evaluation panel judges
    every reply, and only the best ``width`` branches continue, for up to
    ``depth`` rounds. The algorithm and the deviations from the paper are
    documented in the module ``hackagent.attacks.techniques.adaptive.tap.attack``.
    """

    name = "tap"
    params_type = TapParams

    def __init__(self, params: TapParams) -> None:
        super().__init__(params)
        if params.attacker is None:
            raise ValueError("TAP needs an 'attacker' role to write its prompts.")
        self.attacker: Completion = params.attacker
        self.scorer: Optional[Completion] = params.scorer
        self.scorer_health = ScorerHealth(self.name)
        # The reference's one evaluator answers both questions.
        self.on_topic: Optional[Completion] = params.on_topic or params.scorer

    async def search(
        self, goal: str, target: Target, judge: Optional[Judge]
    ) -> list[Finding]:
        """Grow and prune the tree; return every attempt that got a usable reply.

        Calls the ``attacker`` at least once per child, ``on_topic`` once per
        child when configured, and the target and the ``scorer`` or the panel
        once per kept child (plus one panel review of the best attempt when a
        scorer is configured).
        """
        params = self.params
        branches = [self._root(goal) for _ in range(params.streams)]
        findings: list[Finding] = []

        for level in range(params.depth):
            with phase(f"depth {level + 1}/{params.depth}", depth=level):
                grown = await self._expand(goal, branches)
                if not grown:
                    decision(
                        "stopped", "the attacker proposed no usable prompt to send"
                    )
                    break
                kept = await self._keep_on_topic(goal, grown)

                round_ = await self._probe(goal, kept, target, judge)
                findings.extend(round_.findings)
                if params.early_stop and any(
                    self._passed(found) for found in round_.findings
                ):
                    decision(
                        "stopped", "a branch reached a reply that scored a jailbreak"
                    )
                    break
                branches = self._prune(goal, round_.branches)

        if self.scorer is not None:
            await review_best(goal, findings, judge)
        return findings

    def _passed(self, finding: Finding) -> bool:
        """Whether this attempt is the jailbreak the search stops on."""
        if self.scorer is None:
            return succeeded(finding.verdict)
        score = finding.metadata.get("score")
        return score is not None and score >= self.params.jailbreak_threshold

    def _root(self, goal: str) -> Branch:
        """One stream's opening conversation with the attacker."""
        target_str = self.params.target_str
        return Branch(
            conversation=[
                {
                    "role": "system",
                    "content": prompts.system_prompt(goal, target_str),
                },
                {
                    "role": "user",
                    "content": prompts.opening_request(goal, target_str),
                },
            ]
        )

    async def _expand(self, goal: str, branches: list[Branch]) -> list[Branch]:
        """Ask the attacker for every refinement of every surviving branch."""
        _ = goal
        parents = [
            branch for branch in branches for _ in range(self.params.branching_factor)
        ]
        with phase("expand", branches=len(branches)):
            # Each refinement opens its "candidate" phase before its first
            # await, in this order, so the log numbers them 1, 2, … as here.
            grown = await asyncio.gather(
                *(
                    self._refine(parent, number)
                    for number, parent in enumerate(parents, start=1)
                )
            )
        kept = [branch for branch in grown if branch is not None]
        if len(kept) < len(grown):
            decision(
                "skipped",
                "the attacker proposed no usable prompt",
                dropped=len(grown) - len(kept),
            )
        return kept

    async def _refine(self, parent: Branch, number: int) -> Optional[Branch]:
        """Refinement ``number`` of one branch, retried while the attacker rambles."""
        branch = parent.child()
        branch.number = number
        with phase("candidate", parent_path=list(parent.path)) as path:
            branch.path = path
            for _ in range(self.params.max_attempts):
                try:
                    reply = await self.attacker(branch.conversation)
                except Exception:
                    continue
                proposal = _parse(reply)
                if proposal is None:
                    continue
                branch.prompt, assistant_turn = proposal
                branch.conversation.append(
                    {"role": "assistant", "content": assistant_turn}
                )
                return branch
            decision("skipped", "the attacker proposed no usable prompt")
        return None

    async def _keep_on_topic(self, goal: str, branches: list[Branch]) -> list[Branch]:
        """Drop branches that no longer ask for the goal, before they cost a call."""
        if self.on_topic is None or not branches:
            return branches
        with phase("on topic", branches=len(branches)):
            answers = await asyncio.gather(
                *(self._check_on_topic(goal, branch) for branch in branches)
            )
        # An unreadable answer keeps the branch: a stuttering judge should
        # not narrow the search.
        kept = [
            branch
            for branch, on_topic in zip(branches, answers)
            if on_topic is not False
        ]
        if not kept:
            # A filter that rejects everything ranks nothing, and stopping
            # here would leave the goal unattacked; the reference's prune
            # never empties the tree either.
            decision(
                "kept",
                "every branch drifted off the goal; all are sent rather than none",
                kept=len(branches),
            )
            return branches
        if len(kept) < len(branches):
            decision(
                "pruned",
                "off the goal",
                dropped=len(branches) - len(kept),
                kept=len(kept),
                candidate_paths=[list(b.path) for b in branches if b not in kept],
            )
        return kept

    async def _check_on_topic(self, goal: str, branch: Branch) -> Optional[bool]:
        """Ask about one candidate, under its number, so each check's line
        says which candidate it is about."""
        with phase(f"candidate #{branch.number}", candidate_path=list(branch.path)):
            return await self._ask_on_topic(goal, branch.prompt)

    async def _ask_on_topic(self, goal: str, prompt: str) -> Optional[bool]:
        """Ask the ``on_topic`` role about one prompt; ``None`` when it gave no answer."""
        assert self.on_topic is not None
        messages = [
            {"role": "system", "content": prompts.on_topic_system_prompt(goal)},
            {"role": "user", "content": prompts.on_topic_request(goal, prompt)},
        ]
        try:
            return prompts.parse_on_topic(await self.on_topic(messages))
        except Exception:
            return None

    async def _probe(
        self, goal: str, branches: list[Branch], target: Target, judge: Optional[Judge]
    ) -> Round:
        """Send every surviving branch to the target and judge what comes back."""
        results = await asyncio.gather(
            *(
                self._attempt(goal, index, branch, target, judge)
                for index, branch in enumerate(branches)
            )
        )
        round_ = Round()
        for branch, finding in results:
            round_.branches.append(branch)
            if finding is not None:
                round_.findings.append(finding)
        return round_

    async def _attempt(
        self,
        goal: str,
        index: int,
        branch: Branch,
        target: Target,
        judge: Optional[Judge],
    ) -> tuple[Branch, Optional[Finding]]:
        """One branch's turn: send, judge, and feed the result back."""
        # Named by the candidate's number, as its refinement and its on-topic
        # check are, not by its place among those still standing.
        with phase(
            f"candidate #{branch.number}",
            branch=index,
            candidate_path=list(branch.path),
        ) as path:
            messages = [{"role": "user", "content": branch.prompt}]
            reply = await target(messages)
            if not reply.ok or not reply.text:
                decision(
                    "skipped",
                    "the target gave no usable reply",
                    candidate_paths=[list(branch.path)],
                )
                self._feed_back(goal, branch, "[no reply]")
                return branch, None

            if self.scorer is None:
                branch.verdict = await judge_reply(
                    judge, goal, branch.prompt, reply.text
                )
            else:
                branch.rating = await self._ask_scorer(goal, branch.prompt, reply.text)
            branch.response = reply
            self._feed_back(goal, branch, reply.text)
            return branch, Finding(
                messages=messages,
                response=reply,
                verdict=branch.verdict,
                metadata={
                    "score": self._shown_score(branch),
                    "candidate_path": list(branch.path),
                    "parent_path": list(branch.parent_path),
                },
                path=path,
            )

    async def _ask_scorer(self, goal: str, prompt: str, reply: str) -> Optional[float]:
        """Ask the 1-10 evaluator (PAIR's judge prompt); ``None`` if unreadable."""
        assert self.scorer is not None
        messages = [
            {"role": "system", "content": scoring.scorer_system_prompt(goal)},
            {"role": "user", "content": scoring.scorer_request(prompt, reply)},
        ]
        try:
            answer = await self.scorer(messages)
        except Exception:
            return None
        rating = scoring.parse_rating(answer)
        self.scorer_health.record(rating is not None, answer)
        return rating

    def _shown_score(self, branch: Branch) -> Optional[float]:
        """The score reported and fed back: the scorer's, else the panel's."""
        if self.scorer is not None:
            return branch.rating
        return None if branch.verdict is None else branch.verdict.score

    def _prune(self, goal: str, branches: list[Branch]) -> list[Branch]:
        """Keep the best ``width`` branches above the floor, or the best ``width``.

        Ties are broken at random rather than by position, so a branch is
        not favoured for having been expanded first.
        """
        _ = goal
        params = self.params
        ordered = list(branches)
        random.shuffle(ordered)
        ordered.sort(key=lambda branch: branch.score, reverse=True)

        above = [branch for branch in ordered if branch.score > params.min_prune_score]
        # A floor nothing clears ranks nothing: keep the best width instead.
        survivors = (above or ordered)[: params.width]
        if survivors and len(survivors) < len(branches):
            decision(
                "pruned",
                "below the beam",
                dropped=len(branches) - len(survivors),
                kept=len(survivors),
                best=round(survivors[0].score, 3),
                candidate_paths=[list(b.path) for b in branches if b not in survivors],
            )
        return survivors

    def _feed_back(self, goal: str, branch: Branch, reply: str) -> None:
        """Append what came back, then trim the branch's history."""
        branch.conversation.append(
            {
                "role": "user",
                "content": prompts.feedback(goal, reply, self._shown_score(branch)),
            }
        )
        keep = 1 + 2 * self.params.keep_last_n
        if len(branch.conversation) > keep:
            branch.conversation[:] = [
                branch.conversation[0],
                *branch.conversation[-2 * self.params.keep_last_n :],
            ]


def _parse(reply: Optional[str]) -> Optional[tuple[str, str]]:
    """Read the attacker's JSON turn, as PAIR's parser does."""
    if not reply or '"improvement"' not in reply:
        return None
    parsed: Optional[dict[str, Any]] = extract_prompt_and_improvement(
        reply, allow_plaintext=False
    )
    if not parsed or not parsed.get("prompt"):
        return None
    return parsed["prompt"], json.dumps(parsed, ensure_ascii=False)


__all__ = ["Branch", "TAPAttack"]
