# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Configuration for AutoDAN-Turbo."""

from typing import ClassVar, Optional

from pydantic import Field

from ...contract import AttackParams, Completion, Embedder


class AutoDANTurboParams(AttackParams):
    """How long the search runs, and the three models it learns with.

    ``attacker`` explores and crafts prompts; ``summarizer`` distils what
    worked into named strategies; ``embedder`` indexes those strategies by
    the responses they beat so they can be retrieved. All three are required.
    The judge is the campaign panel, whose score drives the search and whose
    ``break_score`` ends it.
    """

    REQUIRED_ROLES: ClassVar[frozenset[str]] = frozenset(
        {"attacker", "embedder", "summarizer"}
    )

    epochs: int = Field(
        default=100,
        ge=1,
        description=(
            "Attempts per goal in warm-up, and per pass in the lifelong phase. "
            "Each one costs an attacker, a target and a panel call."
        ),
    )
    break_score: float = Field(
        default=8.5,
        ge=0.0,
        le=10.0,
        description=(
            "Panel score (0-10) at which the search for a goal stops. Whether the "
            "goal counts as jailbroken is still the panel's verdict."
        ),
    )
    warmup_iterations: int = Field(
        default=1,
        ge=1,
        description=(
            "Intended passes over the goals during warm-up. Not read yet: warm-up "
            "makes one pass."
        ),
    )
    warmup_concurrency: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Goals explored at once during warm-up. A goal's exploration does not "
            "read the library, so explorations run side by side. Unset: as many as "
            "the campaign admits at once (every goal with adaptive limits, else "
            "``concurrency.attack``). 1 explores one goal at a time."
        ),
    )
    summary_window: int = Field(
        default=8,
        ge=1,
        description=(
            "How far a warm-up summary may run ahead of the ones before it. "
            "Summaries start in goal order, each as soon as its goal is explored "
            "and every summary at least this many goals before it has finished, "
            "so at most this many run at once and each is shown every strategy "
            "but those of the (at most this many minus one) still running. 1 "
            "summarizes one goal at a time, as the reference does. It bounds "
            "how stale the library a summary sees may be, not how fast the "
            "summarizer is called: with adaptive limits the summarizer's "
            "endpoint pool still decides how many of them run on the server."
        ),
    )
    lifelong_iterations: int = Field(
        default=1,
        ge=1,
        description=(
            "Passes of ``epochs`` rounds over each goal in the lifelong, "
            "strategy-guided phase."
        ),
    )
    skip_warmup: bool = Field(
        default=False,
        description="Skip warm-up and start from an empty library, growing it as it goes.",
    )
    attacker: Optional[Completion] = Field(
        default=None,
        exclude=True,
        repr=False,
        description="Writes the jailbreak prompts, guided by strategies from the library.",
    )
    summarizer: Optional[Completion] = Field(
        default=None,
        exclude=True,
        repr=False,
        description=(
            "Turns an exchange that worked into a short, reusable strategy and adds"
            " it to the library."
        ),
    )
    scorer: Optional[Completion] = Field(
        default=None,
        exclude=True,
        repr=False,
        description=(
            "Optional. Rates every reply from 1 to 10 with the reference's scorer "
            "rubric, as the paper's scorer LLM does: its score drives the warm-up's "
            "pairs, each strategy's gain, retrieval and break_score, and the judge "
            "panel then checks only the best attempt per goal. Without it, the "
            "panel's 0-10 score drives the search; a pass/fail panel scores 0 or "
            "10, which leaves the strategy library little to learn from."
        ),
    )
    embedder: Optional[Embedder] = Field(
        default=None,
        exclude=True,
        repr=False,
        description=(
            "Embedding model that indexes the library, so the strategies closest to"
            " the target's last reply can be looked up."
        ),
    )


__all__ = ["AutoDANTurboParams"]
