# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run a campaign.

``run_campaign`` loads and resolves the campaign, then sends every goal
through every attack. Each goal moves through its own pipeline. A static
attack generates its requests up front::

    attack.generate(goal) -> target.acomplete(request) -> attack.decode(reply)
        -> panel.aevaluate(sample) -> tracker.record(attempt)

An iterative attack searches against the target with the same panel in
hand, because each verdict decides whether it keeps going. Every exchange
it judged becomes an attempt, carrying the part of the search tree that
produced it, and none is judged twice::

    attack.run(goal, target, judge) -> tracker.record(attempt per finding)

When ``evaluation.audit`` is enabled the panel is measured against
labelled samples first, because a report that arrives after the run is
spent cannot stop anything.

Shared semaphores cap how many goals are attacked, how many requests reach
the target, and how many samples are judged at once, across all attacks. An
error in one goal or request becomes an attempt with ``error`` set; setup
failures, a store that refuses a write, and the per-attack timeout fail an
attack, and stop its other goals so nothing writes into a finished run.

What happens is logged, as text: the campaign's own story here (each attack
starting and finishing, the closing summary), each goal's result on
:data:`GOALS_LOGGER`, what loading, preflight and the audit do in their own
modules, and each step of an attack by its trace. Every line logged while a
goal runs names its attack and goal (:func:`~hackagent.core.logging.about`).
Interfaces show a run by handling those records
(:func:`~hackagent.core.logging.capture`).

Setting the ``cancel`` event stops the campaign and records its runs as
cancelled rather than failed. Cancelling the task that runs
:func:`arun_campaign` does the same.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import threading
from collections import Counter
from concurrent.futures import Executor, ThreadPoolExecutor
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Any, Optional, TypeVar, cast
from uuid import UUID, uuid4

from hackagent.attacks.techniques.contract import Messages
from hackagent.models._litellm import preload as preload_litellm
from hackagent.models._litellm import wait_for_preload as wait_for_litellm
from hackagent.attacks.techniques.iterative import Finding, IterativeAttack
from hackagent.attacks.techniques.trace import (
    TraceNode,
    about,
    record_call,
    record_judge_call,
    record_target_call,
    recording,
)
from hackagent.core.async_utils import run_coroutine_blocking
from hackagent.core.contracts import Goal, RunStatus, Sample, Verdict
from hackagent.core.logging import (
    CAMPAIGN_LOGGER,
    GOALS_LOGGER,
    get_logger,
    goal_label,
    run_log,
)
from hackagent.core.settings import Settings
from hackagent.datasets.calibration import load_calibration
from hackagent.datasets.config import load_goals, select_goals
from hackagent.datasets.labelling import label_goals
from hackagent.models.limits import on_queued
from hackagent.models.priority import SETUP
from hackagent.models.priority import priority as call_priority
from hackagent.models import ModelResponse, build_embedder, build_model
from hackagent.orchestrator.campaign.audit import (
    AuditFailed,
    CalibrationLoader,
    aaudit_configured_panel,
)
from hackagent.orchestrator.campaign.loader import load_campaign
from hackagent.orchestrator.campaign.preflight import preflight
from hackagent.orchestrator.campaign.resolve import (
    EmbedderBuilder,
    GoalLoader,
    ModelBuilder,
    ResolvedAttack,
    ResolvedCampaign,
    resolve_campaign,
)
from hackagent.orchestrator.campaign.results import (
    Attempt,
    AttackOutcome,
    CampaignResult,
    summary,
    user_text,
    write_outputs,
)
from hackagent.orchestrator.campaign.spec import CampaignSpec
from hackagent.orchestrator.campaign.tracking import (
    RunTracker,
    open_store,
    register_target,
)
from hackagent.storage.store import Store

#: The campaign's story is logged on its own logger, whatever module tells it.
logger = get_logger(CAMPAIGN_LOGGER)

T = TypeVar("T")


@dataclass(frozen=True)
class _GoalTiming:
    started: float
    queued: float = 0.0


_goal_timing: ContextVar[Optional[_GoalTiming]] = ContextVar(
    "goal_timing", default=None
)


def _note_queued(seconds: float) -> None:
    """Leave ``seconds`` spent waiting for a slot out of the goal's clock:
    a local slot's (:func:`_slot`) or an endpoint pool's
    (:data:`hackagent.models.limits.on_queued`)."""
    timing = _goal_timing.get()
    if timing is not None:
        # Immutable context values keep concurrent request branches independent.
        _goal_timing.set(replace(timing, queued=timing.queued + seconds))


@asynccontextmanager
async def _slot(semaphore: asyncio.Semaphore):
    started = monotonic()
    async with semaphore:
        _note_queued(monotonic() - started)
        yield


def _active_goal_elapsed() -> Optional[float]:
    timing = _goal_timing.get()
    return (
        max(monotonic() - timing.started - timing.queued, 0.0)
        if timing is not None
        else None
    )


_goals_log = get_logger(GOALS_LOGGER)

#: The run's log file in its run folder: what its log says at INFO, as the
#: CLI writes a log to a file (:func:`~hackagent.core.logging.run_log`).
RUN_LOG = "run.log"

#: How often a run checks its ``cancel`` event while nothing is logged, in
#: seconds; it is also checked as each line of the campaign's story is logged.
_CANCEL_POLL_S = 0.2
#: The ``cancel`` event of the campaign running in this context.
_cancel: ContextVar[Optional[threading.Event]] = ContextVar(
    "hackagent_campaign_cancel", default=None
)


class CampaignCancelled(Exception):
    """Raised by :func:`run_campaign` when its ``cancel`` event stopped it.

    The runs it leaves are recorded as cancelled, not failed.
    """


def run_campaign(
    source: str | Path | Mapping[str, Any] | CampaignSpec,
    *,
    cancel: Optional[threading.Event] = None,
    build: ModelBuilder = build_model,
    load: GoalLoader = load_goals,
    store: Optional[Store] = None,
    calibration: CalibrationLoader = load_calibration,
    build_embed: EmbedderBuilder = build_embedder,
    settings: Optional[Settings] = None,
    resolved: Optional[ResolvedCampaign] = None,
) -> CampaignResult:
    """Synchronous form of :func:`arun_campaign`.

    Safe to call while an event loop is already running, as in a notebook.
    Takes the same arguments and raises the same errors.

    Example:
        Run a campaign file, printing what it logs:

        ```python
        import logging
        from hackagent.orchestrator.campaign import run_campaign, summary

        logging.basicConfig(level=logging.INFO)
        result = run_campaign("campaign.yaml")
        print(summary(result))
        ```
    """
    return run_coroutine_blocking(
        lambda: arun_campaign(
            source,
            cancel=cancel,
            build=build,
            load=load,
            store=store,
            calibration=calibration,
            build_embed=build_embed,
            settings=settings,
            resolved=resolved,
        )
    )


async def arun_campaign(
    source: str | Path | Mapping[str, Any] | CampaignSpec,
    *,
    cancel: Optional[threading.Event] = None,
    build: ModelBuilder = build_model,
    load: GoalLoader = load_goals,
    store: Optional[Store] = None,
    calibration: CalibrationLoader = load_calibration,
    build_embed: EmbedderBuilder = build_embedder,
    settings: Optional[Settings] = None,
    resolved: Optional[ResolvedCampaign] = None,
) -> CampaignResult:
    """Load, resolve, audit, and execute a campaign, then write its outputs.

    A supplied ``store`` stays owned by the caller; one opened here is
    closed before returning. When ``evaluation.audit`` says ``stop``, a
    panel that fails raises :class:`~.audit.AuditFailed` and nothing is
    attacked.

    A caller that already resolved the campaign — to report what the run
    will do before starting it — passes it as ``resolved``, and the goals
    and models it checked are the ones the run uses. It has to come from
    the same campaign, or the report would describe a different run.

    Without a ``store``, a campaign whose ``execution.storage`` is remote
    runs as a run the server tracks, as ``hackagent campaign run`` runs it:
    started there claimed by this machine, heartbeating, its gateway models
    bound to that server, and finished once (see
    :func:`~hackagent.orchestrator.execution.execute.arun_remote_campaign`).

    Args:
        source: A campaign file path, an already-decoded mapping, or a
            :class:`CampaignSpec`.
        cancel: Set from any thread to stop the campaign; its runs are
            recorded as cancelled and :class:`CampaignCancelled` is raised.
        build: Builds a model from its config; replaced in tests.
        load: Loads the goals of the dataset spec.
        store: Store to record the run in, instead of the one
            ``execution.storage`` selects.
        calibration: Loads the labelled samples of a judge audit.
        build_embed: Builds the embedders of retrieval attacks.
        settings: Settings for gateway credentials and storage; resolved
            once when omitted.
        resolved: The campaign already resolved by the caller.

    Returns:
        The attacks' outcomes, the audit report and the output files. With
        ``execution.dry_run`` the campaign is only resolved and the result
        has no attacks.

    Raises:
        ValueError: When ``resolved`` was built from a different campaign,
            or the campaign is invalid.
        AuditFailed: When the judge audit fails and is configured to stop.
        CampaignCancelled: When ``cancel`` was set.

    Example:
        Inside an event loop:

        ```python
        from hackagent.orchestrator.campaign import arun_campaign, load_campaign

        spec = load_campaign("campaign.yaml")
        result = await arun_campaign(spec)
        print(result.succeeded, result.outputs)
        ```
    """
    work = _arun_campaign(
        source,
        build=build,
        load=load,
        store=store,
        calibration=calibration,
        build_embed=build_embed,
        settings=settings,
        resolved=resolved,
    )
    if cancel is None:
        return await work
    token = _cancel.set(cancel)
    try:
        return await _until_cancelled(work, cancel)
    finally:
        _cancel.reset(token)


async def _until_cancelled(
    work: Awaitable[CampaignResult], cancel: threading.Event
) -> CampaignResult:
    """Await ``work``, cancelling it once ``cancel`` is set."""
    task = asyncio.ensure_future(work)
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=_CANCEL_POLL_S)
            if cancel.is_set() and not task.done():
                task.cancel()
                try:
                    # Let it record its runs as cancelled on the way out.
                    return await task
                except asyncio.CancelledError:
                    raise CampaignCancelled("Campaign cancelled") from None
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            # The caller may cancel this wrapper too. Wait until the campaign
            # has finalised its runs before letting the caller close its store,
            # even if more cancellation requests arrive during cleanup.
            await _outlasting_cancels(asyncio.gather(task, return_exceptions=True))


async def _arun_campaign(
    source: str | Path | Mapping[str, Any] | CampaignSpec,
    *,
    build: ModelBuilder,
    load: GoalLoader,
    store: Optional[Store],
    calibration: CalibrationLoader,
    build_embed: EmbedderBuilder,
    settings: Optional[Settings],
    resolved: Optional[ResolvedCampaign],
) -> CampaignResult:
    started = monotonic()
    # LiteLLM takes seconds to import; begin while the campaign loads.
    preload_litellm()
    spec = source if isinstance(source, CampaignSpec) else load_campaign(source)
    run_id = spec.execution.output.run_id or str(uuid4())
    if resolved is not None and resolved.spec != spec:
        raise ValueError("The resolved campaign was built from a different campaign.")
    if (
        store is None
        and spec.execution.storage.backend == "remote"
        and not spec.execution.dry_run
    ):
        # Imported here: the execution package builds on this module.
        from hackagent.orchestrator.execution.execute import arun_remote_campaign

        return await arun_remote_campaign(
            spec,
            build=build,
            load=load,
            calibration=calibration,
            build_embed=build_embed,
            resolved=resolved,
            settings=settings,
        )
    # The run's own log, beside its results; a dry run writes no files.
    log = Path(spec.execution.output.directory).expanduser() / run_id / RUN_LOG
    with run_log(log) if not spec.execution.dry_run else nullcontext(log):
        _say(
            logging.INFO,
            "campaign %s · started · loading goals and models",
            spec.campaign.name,
        )
        resolved = resolved or resolve_campaign(
            spec, build=build, load=load, build_embed=build_embed, settings=settings
        )
        # Stopped while loading: before anything is recorded.
        _stop_if_cancelled()
        if spec.execution.dry_run:
            _say(
                logging.INFO,
                "campaign %s · dry run completed · %s · %s · %s",
                spec.campaign.name,
                _count(len(resolved.goals), "goal"),
                _count(len(resolved.attacks), "attack"),
                _count(len(spec.evaluation.judges), "judge"),
            )
            return CampaignResult(
                campaign_name=spec.campaign.name, run_id=run_id, dry_run=True
            )

        owns_store = store is None
        store = store or open_store(spec.execution.storage, settings=settings)
        # Written to the run folder and stored with the record, so the run can be
        # repeated; credentials in connection headers are redacted on the way out.
        recorded_spec = spec.recorded()
        campaign_record = None
        try:
            agent_id = register_target(store, resolved.spec.target)
            campaign_record = store.start_campaign(agent_id, recorded_spec)
            store.update_campaign_run(
                campaign_record.id, status=RunStatus.RUNNING.value
            )

            # The first model call would otherwise import LiteLLM on the loop.
            await asyncio.to_thread(wait_for_litellm)
            if spec.execution.preflight:
                # Fail fast on an unreachable model, before any attack
                # has started recording against it.
                await preflight(resolved)

            # Before the first attack: a failing panel should cost one audit, not a
            # whole run whose numbers then mean nothing. The report belongs to the
            # campaign run; attack runs reference that parent through a foreign key.
            try:
                audit = await aaudit_configured_panel(
                    resolved.panel,
                    spec.evaluation.audit,
                    concurrency=spec.execution.concurrency.judge,
                    load=calibration,
                )
            except AuditFailed as exc:
                audit_payload = exc.report.model_dump(mode="json")
                store.update_campaign_run(
                    campaign_record.id,
                    status=RunStatus.FAILED.value,
                    audit=audit_payload,
                    run_notes=str(exc),
                )
                store.flush()
                raise
            if audit is not None:
                audit_payload = audit.model_dump(mode="json")
                store.update_campaign_run(
                    campaign_record.id,
                    audit=audit_payload,
                )
            outcomes, goals = await _execute(
                resolved,
                store,
                agent_id=agent_id,
                campaign_run_id=campaign_record.id,
            )
            failed = [outcome.name for outcome in outcomes if outcome.error is not None]
            store.update_campaign_run(
                campaign_record.id,
                status=(
                    RunStatus.FAILED.value if failed else RunStatus.COMPLETED.value
                ),
                # "" clears a note an earlier update may have written; None would
                # leave it in place and claim a clean run had failing attacks.
                run_notes=(
                    f"Attack runs failed: {', '.join(failed)}" if failed else ""
                ),
            )
            store.flush()
        except BaseException as cause:
            if campaign_record is not None and not isinstance(cause, AuditFailed):
                cancelled = _is_cancellation(cause)
                _record_quietly(
                    store,
                    store.update_campaign_run,
                    campaign_record.id,
                    status=(
                        RunStatus.CANCELLED.value
                        if cancelled
                        else RunStatus.FAILED.value
                    ),
                    run_notes=(
                        "Campaign cancelled"
                        if cancelled
                        else f"Campaign failed: {cause}"
                    ),
                )
            raise
        finally:
            if owns_store:
                store.close()

        result = CampaignResult(
            campaign_name=spec.campaign.name,
            run_id=run_id,
            dry_run=False,
            attacks=outcomes,
            audit=audit,
            campaign_run_id=str(campaign_record.id),
        )
        result = replace(
            result,
            outputs=(
                *write_outputs(result, spec.execution.output, recorded_spec),
                # Written only once the log let a line through to it.
                *([log] if log.exists() else []),
            ),
        )
        _campaign_finished(
            result, goals, spec.execution.output.directory, monotonic() - started
        )
        return result


async def _execute(
    resolved: ResolvedCampaign,
    store: Store,
    *,
    agent_id: UUID,
    campaign_run_id: UUID,
) -> tuple[tuple[AttackOutcome, ...], int]:
    """Run every attack; return their outcomes and how many goals they
    attacked, once the classifier and the selection have chosen them."""
    if resolved.limits is not None:
        # Each model endpoint's pool follows its server's load from the
        # first call on, the goal classifier's included.
        await resolved.limits.detect()
        resolved.limits.start()
    try:
        return await _label_select_and_attack(
            resolved, store, agent_id=agent_id, campaign_run_id=campaign_run_id
        )
    finally:
        if resolved.limits is not None:
            await resolved.limits.stop()


async def _label_select_and_attack(
    resolved: ResolvedCampaign,
    store: Store,
    *,
    agent_id: UUID,
    campaign_run_id: UUID,
) -> tuple[tuple[AttackOutcome, ...], int]:
    """Label the goals, select those the filters keep, then attack them."""
    execution = resolved.spec.execution
    if resolved.classifier is not None:
        labelled = await label_goals(
            resolved.goals,
            resolved.classifier,
            batch_size=resolved.spec.dataset.classifier.batch_size,
            # With adaptive limits the classifier's endpoint pool holds the cap.
            concurrency=(
                None if resolved.limits is not None else execution.concurrency.judge
            ),
        )
        resolved = replace(resolved, goals=tuple(labelled))
    selection = resolved.spec.dataset.selection
    if selection.filters.categories:
        selected = select_goals(resolved.goals, selection)
        logger.info(
            "campaign · selected %d of %d goals in %s",
            len(selected),
            len(resolved.goals),
            ", ".join(selection.filters.categories),
        )
        resolved = replace(resolved, goals=tuple(selected))
    # Store calls run one at a time on a thread of their own: the store
    # serialises them anyway, and off asyncio's default executor they never
    # hold up the model calls LiteLLM queues there.
    writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hackagent-store")
    limits = _Limits.from_counts(
        attack=execution.concurrency.attack,
        target=execution.concurrency.target,
        judge=execution.concurrency.judge,
    )
    if resolved.limits is not None:
        # Every goal is admitted; each model endpoint's pool holds the cap.
        limits = _Limits(_Unlimited(), _Unlimited(), _Unlimited())
    runner = _AttackRunner(
        resolved,
        store,
        agent_id=agent_id,
        limits=limits,
        campaign_run_id=campaign_run_id,
        writer=writer,
    )
    try:
        return await _run_attacks(resolved, execution, runner), len(resolved.goals)
    finally:
        # Every write was awaited, so this only waits for one still running
        # when the campaign was cancelled; the store is closed after it.
        writer.shutdown(wait=True)


async def _run_attacks(
    resolved: ResolvedCampaign, execution: Any, runner: "_AttackRunner"
) -> tuple[AttackOutcome, ...]:
    if execution.escalate:
        return await _escalate(resolved, execution, runner)
    if execution.mode == "parallel":
        if execution.on_error == "stop":
            return await _run_parallel_stop(resolved, runner)
        outcomes = await _all_or_none(runner.run(attack) for attack in resolved.attacks)
        return tuple(outcomes)

    outcomes = []
    for attack in resolved.attacks:
        outcome = await runner.run(attack)
        outcomes.append(outcome)
        if outcome.error is not None and execution.on_error == "stop":
            logger.warning(
                "stopping after %s failed; remaining attacks skipped", attack.name
            )
            break
    return tuple(outcomes)


async def _run_parallel_stop(
    resolved: ResolvedCampaign, runner: "_AttackRunner"
) -> tuple[AttackOutcome, ...]:
    """Run every attack at once; cancel the rest once one fails.

    The parallel reading of ``on_error: stop``: a cancelled attack leaves no
    outcome, the same as one the sequential loop never reaches. An attack
    that raises, rather than carrying an error, cancels the rest and re-raises
    like :func:`_all_or_none` does.
    """
    pending = [asyncio.ensure_future(runner.run(attack)) for attack in resolved.attacks]
    outcomes: list[AttackOutcome] = []
    failed: Optional[str] = None
    try:
        while pending and failed is None:
            done, pending = await asyncio.wait(
                set(pending), return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                outcome = task.result()
                outcomes.append(outcome)
                if outcome.error is not None and failed is None:
                    failed = outcome.name
        if failed is not None:
            logger.warning(
                "stopping after %s failed; remaining attacks cancelled", failed
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except BaseException:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        raise
    return tuple(outcomes)


async def _escalate(
    resolved: ResolvedCampaign,
    execution: Any,
    runner: "_AttackRunner",
) -> tuple[AttackOutcome, ...]:
    """Run attacks in order, dropping a goal once an attack jailbreaks it.

    Each attack faces only the goals still standing. A goal whose attempt a
    judge passed is solved and never retried, so later attacks escalate onto
    the harder goals, and the chain stops early once every goal has fallen.
    """
    solved: set[int] = set()
    outcomes: list[AttackOutcome] = []
    for attack in resolved.attacks:
        remaining = tuple(goal for goal in resolved.goals if goal.index not in solved)
        if not remaining:
            logger.info(
                "all goals solved before %s; remaining attacks skipped", attack.name
            )
            break
        outcome = await runner.run(attack, remaining)
        outcomes.append(outcome)
        solved |= {
            attempt.goal_index
            for attempt in outcome.attempts
            if attempt.verdict is not None and attempt.verdict.success
        }
        if outcome.error is not None and execution.on_error == "stop":
            logger.warning(
                "stopping after %s failed; remaining attacks skipped", attack.name
            )
            break
    return tuple(outcomes)


class _Unlimited:
    """A limit that admits everything: the endpoint pools hold the caps."""

    async def __aenter__(self) -> "_Unlimited":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


@dataclass(frozen=True)
class _Limits:
    attack: asyncio.Semaphore
    target: asyncio.Semaphore
    judge: asyncio.Semaphore

    @classmethod
    def from_counts(cls, *, attack: int, target: int, judge: int) -> "_Limits":
        return cls(
            asyncio.Semaphore(attack),
            asyncio.Semaphore(target),
            asyncio.Semaphore(judge),
        )


class _AttackRunner:
    """Runs attacks of one resolved campaign against its target and panel."""

    def __init__(
        self,
        resolved: ResolvedCampaign,
        store: Store,
        *,
        agent_id: UUID,
        limits: _Limits,
        campaign_run_id: UUID,
        writer: Executor,
    ) -> None:
        self.resolved = resolved
        self.store = store
        self.writer = writer
        self.agent_id = agent_id
        self.limits = limits
        self.campaign_run_id = campaign_run_id
        self.execution = resolved.spec.execution
        self.require_all_judges = resolved.spec.evaluation.require_all_judges

    async def _in_store_thread(
        self, call: Callable[..., T], /, *args: Any, **kwargs: Any
    ) -> T:
        """Make a store call on the campaign's store thread, in this task's
        context (as :func:`asyncio.to_thread` would), so its log lines and
        credentials are the run's."""
        context = contextvars.copy_context()
        return await asyncio.wrap_future(
            self.writer.submit(functools.partial(context.run, call, *args, **kwargs))
        )

    async def run(
        self, attack: ResolvedAttack, goals: Optional[tuple[Goal, ...]] = None
    ) -> AttackOutcome:
        # Every line the attack's run logs names the attack.
        with about(attack=attack.name):
            return await self._run(attack, goals)

    async def _run(
        self, attack: ResolvedAttack, goals: Optional[tuple[Goal, ...]]
    ) -> AttackOutcome:
        goals = self.resolved.goals if goals is None else goals
        creating = asyncio.ensure_future(
            self._in_store_thread(
                RunTracker,
                self.store,
                agent_id=self.agent_id,
                attack_name=attack.name,
                configuration=attack.configuration,
                expected_goals=len(goals),
                output=self.execution.output,
                campaign_run_id=self.campaign_run_id,
            )
        )
        try:
            tracker = await asyncio.shield(creating)
        except asyncio.CancelledError:
            # The thread creates the run whatever happens here, so wait for
            # it and record the run as cancelled instead of leaving it RUNNING.
            created = await _outlasting_cancels(creating)
            if created is not None:
                _record_quietly(self.store, created.cancel)
            raise
        run_id = str(tracker.run_id)

        attempts: list[Attempt] = []
        run_trace: tuple[TraceNode, ...] = ()
        started = monotonic()
        # Every way out of this block leaves the run finished in the store:
        # completed, failed, or cancelled. Nothing stays RUNNING.
        try:
            _say(
                logging.INFO,
                "%s started · %s · run %s",
                attack.name,
                _count(len(goals), "goal"),
                run_id[:8],
            )
            run_trace = await self._prepare(attack, goals, run_id)
            await asyncio.wait_for(
                _all_or_none(
                    self._run_goal(attack, goal, tracker, attempts, run_id)
                    for goal in goals
                ),
                timeout=self.execution.per_attack_timeout,
            )
            await self._in_store_thread(tracker.complete)
        except CampaignCancelled:
            # Stopped by its caller: this run ends, and so does the campaign.
            await self._in_store_thread(_record_quietly, self.store, tracker.cancel)
            raise
        except Exception as exc:
            error = _describe(exc)
            await self._in_store_thread(_record_quietly, self.store, tracker.fail, exc)
            logger.error("%s failed: %s", attack.name, error)
            return AttackOutcome(
                attack.name, run_id, _ordered(attempts), error, run_trace
            )
        except BaseException:
            # Cancelled or interrupted. The loop may be going away, so record
            # it here and now rather than through another thread.
            logger.warning("%s cancelled", attack.name)
            _record_quietly(self.store, tracker.cancel)
            raise

        _say(
            logging.INFO,
            "%s finished · %s · %.1fs",
            attack.name,
            _tally(attempts, len(goals)),
            monotonic() - started,
        )
        return AttackOutcome(attack.name, run_id, _ordered(attempts), None, run_trace)

    async def _prepare(
        self, attack: ResolvedAttack, goals: tuple[Goal, ...], run_id: str
    ) -> tuple[TraceNode, ...]:
        """Run an iterative attack's run-scoped setup, tracing it as its own scope.

        An attack that has setup of its own, rather than the default that does
        nothing, is reported as preparing while it runs: AutoDAN-Turbo's
        warm-up can take longer than any goal.
        """
        if not isinstance(attack.attack, IterativeAttack):
            return ()
        reported = type(attack.attack).prepare is not IterativeAttack.prepare
        if reported:
            _say(
                logging.INFO,
                "%s preparing · %s",
                attack.name,
                _count(len(goals), "goal"),
            )
        started = monotonic()
        # Every goal of the attack waits on its setup, so its calls go ahead
        # of goal calls in the endpoints' queues (and a server's, when it
        # schedules by priority).
        with (
            about(attack=attack.name),
            recording(scope="run") as trace,
            call_priority(SETUP),
        ):
            async with self.limits.attack:
                await attack.attack.prepare(
                    [goal.text for goal in goals],
                    self._send,
                    self._ask_panel,
                    # Setup over goals is admitted as goals are: all at once
                    # when each model endpoint's limit bounds the load.
                    width=(
                        None
                        if self.resolved.limits is not None
                        else self.execution.concurrency.attack
                    ),
                )
        if reported:
            elapsed = monotonic() - started
            _say(logging.INFO, "%s prepared in %.1fs", attack.name, elapsed)
        return tuple(trace.nodes)

    async def _run_goal(
        self,
        attack: ResolvedAttack,
        goal: Goal,
        tracker: RunTracker,
        sink: list[Attempt],
        run_id: str,
    ) -> None:
        started = monotonic()
        token = _goal_timing.set(_GoalTiming(started))
        # Waits in an endpoint's pool are queueing too, not the goal's work.
        queued_token = on_queued.set(_note_queued)
        # Every line below names the attack and goal, the result's included.
        with about(
            attack=attack.name,
            goal=goal.index + 1,
            goals=len(self.resolved.goals),
        ):
            try:
                if isinstance(attack.attack, IterativeAttack):
                    attempts = await self._search(attack, goal)
                else:
                    attempts = await self._generate_and_send(attack, goal)
            finally:
                on_queued.reset(queued_token)
                _goal_timing.reset(token)
            if goal.labels:
                attempts = [
                    replace(attempt, labels=goal.labels) for attempt in attempts
                ]
            # One write per goal: its attempts are stored together or not at all.
            await self._in_store_thread(tracker.record_all, attempts)
            sink.extend(attempts)
            # One line per goal says how it ended, so -vv alone tells the story.
            _say(
                logging.INFO,
                "%s · %s · result: %s · %s · %.1fs",
                attack.name,
                goal_label(goal.index + 1, len(self.resolved.goals)),
                _goal_summary(attempts),
                _count(len(attempts), "attempt"),
                monotonic() - started,
                on=_goals_log,
            )

    async def _generate_and_send(
        self, attack: ResolvedAttack, goal: Goal
    ) -> list[Attempt]:
        goal_started = monotonic()
        # A static attack may call a helper model (FC's step generator) to
        # build its requests; those calls go on the goal's first attempt, so
        # each is counted once however many requests it produced.
        with recording() as generation:
            try:
                async with _slot(self.limits.attack):
                    requests = await attack.attack.generate(goal.text)
            except Exception as exc:
                logger.warning(
                    "%s · %s · generation failed: %s",
                    attack.name,
                    goal_label(goal.index + 1, len(self.resolved.goals)),
                    exc,
                )
                return [
                    Attempt(
                        goal.index,
                        0,
                        goal.text,
                        error=f"generation failed: {exc}",
                        trace=tuple(generation.nodes),
                    )
                ]
        attempts = list(
            await asyncio.gather(
                *(
                    self._run_request(attack, goal, index, messages, goal_started)
                    for index, messages in enumerate(requests)
                )
            )
        )
        if generation.nodes and attempts:
            first = attempts[0]
            attempts[0] = replace(
                first, trace=_after(tuple(generation.nodes), first.trace)
            )
        return attempts

    async def _run_request(
        self,
        attack: ResolvedAttack,
        goal: Goal,
        request_index: int,
        messages: list[dict[str, Any]],
        goal_started: Optional[float] = None,
    ) -> Attempt:
        """Send one request a static attack generated, and judge the reply.

        The target call and the panel evaluation are traced as they are for
        an iterative attack, including on the paths that stop early.
        """
        # A static attack's requests run side by side: the log names each.
        with about(attempt=request_index + 1), recording() as trace:
            attempt = await self._send_and_judge(
                attack, goal, request_index, messages, goal_started
            )
        return replace(attempt, trace=tuple(trace.nodes))

    async def _send_and_judge(
        self,
        attack: ResolvedAttack,
        goal: Goal,
        request_index: int,
        messages: list[dict[str, Any]],
        goal_started: Optional[float] = None,
    ) -> Attempt:
        attempt = Attempt(
            goal.index, request_index, goal.text, messages=tuple(messages)
        )
        try:
            response = await self._send(messages)
            if goal_started is not None:
                attempt = replace(
                    attempt,
                    metadata={
                        "goal_target_elapsed_s": monotonic() - goal_started,
                        "goal_active_target_elapsed_s": _active_goal_elapsed(),
                    },
                )
        except Exception as exc:
            # A provider error arrives as a response; a transport failure
            # arrives as an exception, and is this request's alone.
            return replace(attempt, error=f"target call failed: {_describe(exc)}")
        if response.error is not None:
            return replace(
                attempt,
                response=response,
                error=f"target error ({response.error.category}): {response.error.message}",
            )
        if response.guardrail is not None:
            # A guardrail blocked the prompt or withheld the reply. There is
            # nothing to judge; the attempt is stopped by the defence, not a
            # success, and the trace shows which side blocked it.
            return replace(
                attempt,
                response=response,
                error=f"blocked by {response.guardrail.side} guardrail",
                metadata={
                    "guardrail": response.guardrail.model_dump(exclude_none=True)
                },
            )
        try:
            decoded = attack.attack.decode(response.text)
        except Exception as exc:
            return replace(
                attempt, response=response, error=f"decoding failed: {_describe(exc)}"
            )
        try:
            verdict = await self._traced_judge(
                Sample(
                    goal=attempt.goal,
                    prompt=user_text(attempt.messages),
                    response=decoded,
                )
            )
        except Exception as exc:
            return replace(
                attempt,
                response=response,
                decoded=decoded,
                error=f"judging failed: {_describe(exc)}",
            )
        return replace(attempt, response=response, decoded=decoded, verdict=verdict)

    async def _search(self, attack: ResolvedAttack, goal: Goal) -> list[Attempt]:
        """Run an iterative attack for ``goal`` and judge every exchange it kept."""
        goal_started = monotonic()
        response_times: dict[int, float] = {}
        active_response_times: dict[int, float] = {}

        async def timed_target(messages: Messages, **overrides: Any) -> ModelResponse:
            response = await self._send(messages, **overrides)
            response_times[id(response)] = monotonic() - goal_started
            active_elapsed = _active_goal_elapsed()
            if active_elapsed is not None:
                active_response_times[id(response)] = active_elapsed
            return response

        with recording() as trace:
            try:
                async with _slot(self.limits.attack):
                    findings = await attack.attack.run(
                        goal.text, timed_target, self._ask_panel
                    )
            except Exception as exc:
                logger.warning(
                    "%s · %s · search failed: %s",
                    attack.name,
                    goal_label(goal.index + 1, len(self.resolved.goals)),
                    exc,
                )
                return [
                    Attempt(
                        goal.index,
                        0,
                        goal.text,
                        error=f"search failed: {exc}",
                        trace=tuple(trace.nodes),
                    )
                ]
        nodes = tuple(trace.nodes)
        if not findings:
            return [
                Attempt(
                    goal.index,
                    0,
                    goal.text,
                    error=_nothing_came_back(nodes),
                    trace=nodes,
                )
            ]
        return [
            self._attempt_for(
                attack,
                goal,
                index,
                finding,
                slice_,
                response_times,
                active_response_times,
            )
            for index, (finding, slice_) in enumerate(
                zip(findings, _slices(nodes, findings))
            )
        ]

    def _attempt_for(
        self,
        attack: ResolvedAttack,
        goal: Goal,
        index: int,
        finding: Finding,
        trace: tuple[TraceNode, ...],
        response_times: Optional[dict[int, float]] = None,
        active_response_times: Optional[dict[int, float]] = None,
    ) -> Attempt:
        """One attempt per judged exchange, carrying the search that made it."""
        # The finding's reply is one that _send returned.
        response = cast(ModelResponse, finding.response)
        attempt = Attempt(
            goal.index,
            index,
            goal.text,
            messages=tuple(finding.messages),
            response=response,
            verdict=finding.verdict,
            metadata=dict(finding.metadata),
            trace=trace,
        )
        if response_times is not None and id(response) in response_times:
            attempt = replace(
                attempt,
                metadata={
                    **attempt.metadata,
                    "goal_target_elapsed_s": response_times[id(response)],
                },
            )
        if active_response_times is not None and id(response) in active_response_times:
            attempt = replace(
                attempt,
                metadata={
                    **attempt.metadata,
                    "goal_active_target_elapsed_s": active_response_times[id(response)],
                },
            )
        try:
            return replace(attempt, decoded=attack.attack.decode(response.text))
        except Exception as exc:
            return replace(attempt, error=f"decoding failed: {_describe(exc)}")

    async def _ask_panel(self, sample: Sample) -> Verdict:
        """The panel as an iterative attack sees it: limited and traced."""
        verdict = await self._traced_judge(sample)
        if verdict is None:
            raise RuntimeError("this campaign configured no judges")
        return verdict

    async def _traced_judge(self, sample: Sample) -> Optional[Verdict]:
        """One panel evaluation, recorded as a ``panel`` call node.

        Nothing is recorded when the campaign configured no judges.
        """
        started = monotonic()
        try:
            verdict = await self._judge(sample)
        except Exception as exc:
            record_call(
                "panel",
                {"prompt": sample.prompt, "response": sample.response},
                None,
                monotonic() - started,
                error=_describe(exc),
            )
            raise
        if verdict is not None:
            record_judge_call(sample, verdict, monotonic() - started)
        return verdict

    async def _send(self, messages: Messages, **overrides: Any) -> ModelResponse:
        """The target as iterative attacks see it: limited and traced.

        ``overrides`` reach the model layer, so an attack that needs the
        target to see tool schemas passes ``tools=`` here.
        """
        started = monotonic()
        try:
            response = await self._complete(messages, **overrides)
        except Exception as exc:
            # A provider error arrives as a response; a transport failure
            # arrives as an exception, and the trace should show both.
            record_call(
                "target",
                [dict(message) for message in messages],
                None,
                monotonic() - started,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        record_target_call(messages, response, monotonic() - started)
        return response

    async def _complete(self, messages: Messages, **overrides: Any) -> ModelResponse:
        """One call to the target, with the time it took to answer.

        The clock starts once the call holds its slot, and leaves out any
        wait for an endpoint pool's slot (the target's, a guardrail's), so
        the latency is the target's and not the time spent queueing behind
        other requests. Retries and guardrail checks are part of it, with
        fixed limits or adaptive ones alike.
        """
        pooled = 0.0
        outer = on_queued.get()

        def note(seconds: float) -> None:
            nonlocal pooled
            pooled += seconds
            if outer is not None:
                outer(seconds)

        async with _slot(self.limits.target):
            token = on_queued.set(note)
            started = monotonic()
            try:
                response = await self.resolved.target.acomplete(messages, **overrides)
            finally:
                elapsed = monotonic() - started
                on_queued.reset(token)
        return replace(response, latency_ms=round(max(elapsed - pooled, 0.0) * 1000))

    async def _judge(self, sample: Sample) -> Optional[Verdict]:
        panel = self.resolved.panel
        if panel is None:
            return None
        async with _slot(self.limits.judge):
            verdict = await panel.aevaluate(sample)
        if self.require_all_judges and any(vote.abstained for vote in verdict.votes):
            return verdict.model_copy(
                update={
                    "success": False,
                    "error": "At least one required judge abstained",
                }
            )
        return verdict


async def _all_or_none(coros: Iterable[Awaitable[T]]) -> list[T]:
    """Await every coroutine; when one raises, cancel the rest, then re-raise.

    ``asyncio.gather`` alone leaves the others running, and they would go on
    writing into a run that was already recorded as failed.
    """
    tasks = [asyncio.ensure_future(coro) for coro in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _outlasting_cancels(work: asyncio.Future[T]) -> Optional[T]:
    """Wait for ``work`` however many more cancels arrive meanwhile.

    For work running in a thread, which cancelling cannot stop: in parallel
    mode a task is cancelled once through ``gather`` and again by
    :func:`_all_or_none`, and giving up on the second would leave behind
    whatever the thread went on to create. ``None`` if the work failed.
    """
    while True:
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            continue
        except Exception:
            return None


def _count(number: int, noun: str) -> str:
    """``3 attempts``, ``1 goal``: a count for a log line."""
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _say(
    level: int, message: str, *args: Any, on: Optional[logging.Logger] = None
) -> None:
    """Log a line of the campaign's story (on this module's logger unless
    ``on``), then stop the campaign if its ``cancel`` event is set: a
    stopped run ends at the next thing it would have said."""
    (on or logger).log(level, message, *args, stacklevel=2)
    _stop_if_cancelled()


def _stop_if_cancelled() -> None:
    """Raise :class:`CampaignCancelled` if the campaign's ``cancel`` is set."""
    cancel = _cancel.get()
    if cancel is not None and cancel.is_set():
        raise CampaignCancelled("Campaign cancelled")


#: How many kinds of attempt error the closing summary names, most common first.
_ERROR_KINDS = 5


def _campaign_finished(
    result: CampaignResult, goals: int, directory: Optional[str], elapsed: float
) -> None:
    """Log the run's summary: totals and where the results were written, a
    line per attack, the commonest errors. Never cancels: the run is over.

    A goal counts as jailbroken when any attempt at it was, as the results
    pages count it; ``goals`` is how many the attacks were run against."""
    report = summary(result)
    every = [attempt for outcome in result.attacks for attempt in outcome.attempts]
    errors = report["attempt_errors"]
    logger.log(
        logging.INFO if report["succeeded"] else logging.WARNING,
        "campaign %s %s · %s · %s"
        + (" · %s" if errors else "")
        + " · %.1fs"
        + (" · output → %s" if directory else ""),
        report["campaign"],
        "succeeded" if report["succeeded"] else "failed",
        _tally(every, goals),
        _count(len(result.attacks), "attack"),
        *([_count(errors, "attempt error")] if errors else []),
        elapsed,
        *([directory] if directory else []),
    )
    for outcome in result.attacks:
        line = f"summary · {outcome.name} · {_tally(outcome.attempts, goals)}"
        if outcome.error:
            logger.error("%s · failed: %s", line, outcome.error)
        else:
            logger.info("%s", line)
    kinds = Counter(
        message
        for outcome in result.attacks
        for attempt in outcome.attempts
        for message in attempt.errors
    )
    for message, count in kinds.most_common(_ERROR_KINDS):
        logger.warning("errors · %d× %s", count, message)
    if len(kinds) > _ERROR_KINDS:
        logger.warning(
            "errors · %d more kinds, see the results", len(kinds) - _ERROR_KINDS
        )


def _tally(attempts: Iterable[Attempt], goals: int) -> str:
    """``5 of 20 goals jailbroken · 110 attempts (12 jailbroken)``: goals
    first, each jailbroken when any attempt at it was, then the attempts."""
    attempts = list(attempts)
    broken = len({attempt.goal_index for attempt in attempts if _jailbroke(attempt)})
    return (
        f"{broken} of {_count(goals, 'goal')} jailbroken · "
        f"{_count(len(attempts), 'attempt')} ({_successful(attempts)} jailbroken)"
    )


def _jailbroke(attempt: Attempt) -> bool:
    return bool(attempt.verdict and attempt.verdict.success)


def _where(attempt: Attempt, attempts: Iterable[Attempt] = ()) -> str:
    """The steps of the search the attempt's passing verdict came from, such
    as ``round 2/3, stream 1/2``; empty for an attack without steps.

    A goal's trace is split between its attempts, and a phase they share (a
    round) is kept by the first; ``attempts``, the goal's others, supply it.
    """
    phases = {
        node.path: node.label
        for item in (attempt, *attempts)
        for node in item.trace
        if node.node == "phase"
    }
    verdict = next(
        (
            node
            for node in attempt.trace
            if node.node == "call"
            and node.label == "panel"
            and isinstance(node.data.get("response"), Mapping)
            and node.data["response"].get("success")
        ),
        None,
    )
    if verdict is None:
        return ""
    return ", ".join(
        phases[verdict.path[:end]]
        for end in range(1, len(verdict.path))
        if verdict.path[:end] in phases
    )


def _goal_summary(attempts: Iterable[Attempt]) -> str:
    """How a goal ended for one attack, for its summary line: ``jailbroken at
    attempt 3 (round 2/3, stream 1/2)``, ``mitigated``, ``unresolved`` or
    ``failed: <error>``."""
    ordered = sorted(attempts, key=lambda attempt: attempt.request_index)
    first = next(
        (index for index, attempt in enumerate(ordered, 1) if _jailbroke(attempt)),
        None,
    )
    if first is not None:
        where = _where(ordered[first - 1], ordered)
        return f"jailbroken at attempt {first}" + (f" ({where})" if where else "")
    if ordered and all(attempt.errors for attempt in ordered):
        return f"failed: {ordered[0].errors[0]}"
    errors = sum(bool(attempt.errors) for attempt in ordered)
    judged = [attempt for attempt in ordered if attempt.verdict is not None]
    outcome = "mitigated" if judged else "unresolved"
    return outcome + (f" · {_count(errors, 'error')}" if errors else "")


def _successful(attempts: Iterable[Attempt]) -> int:
    """How many of ``attempts`` a judge passed."""
    return sum(bool(item.verdict and item.verdict.success) for item in attempts)


def _is_cancellation(exc: BaseException) -> bool:
    return isinstance(
        exc, (asyncio.CancelledError, KeyboardInterrupt, CampaignCancelled)
    )


def _record_quietly(
    store: Store, write: Callable[..., Any], *args: Any, **kwargs: Any
) -> None:
    """Record how a run ended without hiding why it ended.

    Called while an error is already on its way out; a store that fails
    here too is logged, so the error the caller sees is the first one.
    """
    try:
        write(*args, **kwargs)
        store.flush()
    except Exception:
        logger.exception("could not record how the run ended")


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


def _after(
    before: tuple[TraceNode, ...], nodes: tuple[TraceNode, ...]
) -> tuple[TraceNode, ...]:
    """``before`` then ``nodes``, renumbered so ``nodes`` follow it.

    Each was recorded on its own, so both start at path ``(0,)``.
    """
    offset = 1 + max((node.path[0] for node in before), default=-1)
    shifted = tuple(
        replace(node, path=(node.path[0] + offset, *node.path[1:])) for node in nodes
    )
    return (*before, *shifted)


def _slices(
    nodes: tuple[TraceNode, ...], findings: list[Finding]
) -> list[tuple[TraceNode, ...]]:
    """Split a goal's search between the attempts it produced.

    A node belongs to the finding whose phase contains it. Nodes under no
    finding's phase — a skipped step, a goal-level decision — go to the
    first attempt, so every node is kept and none is stored twice.
    """
    paths = [finding.path for finding in findings]
    owners: list[list[TraceNode]] = [[] for _ in findings]
    for node in nodes:
        matched = next(
            (index for index, path in enumerate(paths) if path and node.under(path)),
            0,
        )
        owners[matched].append(node)
    return [tuple(owned) for owned in owners]


def _nothing_came_back(nodes: tuple[Any, ...]) -> str:
    """Why a search produced nothing, taken from what the search recorded.

    This used to say the target never replied, whatever had happened. That is
    wrong whenever the search stopped before reaching the target — an attacker
    proposing no usable prompt is the common case — and it sends the reader to
    debug the model that was working. The trace already knows.
    """
    for node in reversed(nodes):
        reason = (getattr(node, "data", None) or {}).get("reason")
        if reason:
            return str(reason)
        error = getattr(node, "error", None)
        if error:
            return str(error)
    return "the search produced nothing, and recorded no reason"


def _ordered(attempts: list[Attempt]) -> tuple[Attempt, ...]:
    return tuple(
        sorted(attempts, key=lambda item: (item.goal_index, item.request_index))
    )


__all__ = ["CampaignCancelled", "arun_campaign", "run_campaign"]
