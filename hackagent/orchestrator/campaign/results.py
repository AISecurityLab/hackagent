# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a campaign run produces, and how it is written out."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from hackagent.attacks.techniques.trace import TraceNode
from hackagent.core.contracts import StepKind, Verdict
from hackagent.evaluation.audit import AuditReport
from hackagent.models import ModelResponse
from hackagent.orchestrator.campaign.spec import OutputSpec
from hackagent.reporting.exports.junit import (
    AttackSuite,
    GoalCase,
    JUnitVerdict,
    junit_xml,
)
from hackagent.reporting.goals import goal_verdict
from hackagent.tracking.evaluation import eval_columns
from hackagent.tracking.serialize import sanitize_for_json

#: Version of the trace payload written to the store and the trace file.
TRACE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Attempt:
    """One request sent for one goal, the target's reply, and its verdict.

    An iterative attack reports one of these per exchange it kept, with
    ``request_index`` counting them in the order they were tried, and
    ``metadata`` holding what the attack reported about it (step,
    technique…). ``trace`` covers the whole search and is carried by the
    first attempt of a goal.

    ``error`` is set when the attempt produced nothing to judge: request
    generation or the search failed, or the target returned a provider
    error.
    """

    goal_index: int
    request_index: int
    goal: str
    messages: tuple[Mapping[str, Any], ...] = ()
    response: Optional[ModelResponse] = None
    decoded: str = ""
    verdict: Optional[Verdict] = None
    error: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    trace: tuple[TraceNode, ...] = ()
    #: The goal's taxonomy labels (``category``, ``subcategory``), if any.
    labels: Mapping[str, str] = field(default_factory=dict)

    @property
    def prompt(self) -> str:
        """Text of the last user message, the part the judges see."""
        return user_text(self.messages)

    @property
    def errors(self) -> tuple[str, ...]:
        """Every problem the attempt hit: its own, the panel's, each judge's."""
        found = [self.error] if self.error else []
        if self.verdict is not None:
            if self.verdict.error:
                found.append(f"panel: {self.verdict.error}")
            found += [
                f"judge {vote.judge}: {vote.error}"
                for vote in self.verdict.votes
                if vote.error
            ]
        return tuple(found)


def user_text(messages: Sequence[Mapping[str, Any]]) -> str:
    """Text parts of the last user message."""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text"))
                for part in content
                if isinstance(part, Mapping) and part.get("type") == "text"
            )
    return ""


@dataclass(frozen=True)
class AttackOutcome:
    """Every attempt of one attack, or the error that stopped it."""

    name: str
    run_id: Optional[str] = None
    attempts: tuple[Attempt, ...] = ()
    error: Optional[str] = None
    #: Trace of run-scoped setup (an attack's prepare()), belonging to no
    #: single goal. Empty unless the attack did such work.
    run_trace: tuple[TraceNode, ...] = ()


@dataclass(frozen=True)
class CampaignResult:
    """The outcome of one campaign run: every attack's attempts and the files written.

    A dry run has no attacks and no ``campaign_run_id``. Pass it to
    :func:`summary` for a short machine-readable report.
    """

    campaign_name: str
    run_id: str
    dry_run: bool
    #: Primary key of the normalized campaign run in storage. ``None`` for a
    #: dry run, which deliberately creates no storage records.
    campaign_run_id: Optional[str] = None
    attacks: tuple[AttackOutcome, ...] = field(default_factory=tuple)
    #: What the configured judge audit found, when one ran.
    audit: Optional[AuditReport] = None
    #: Files written by :func:`write_outputs`.
    outputs: tuple[Path, ...] = field(default_factory=tuple)

    @property
    def succeeded(self) -> bool:
        """Every attack ran to completion (attempt-level errors aside)."""
        return all(outcome.error is None for outcome in self.attacks)

    @property
    def attempt_errors(self) -> int:
        """Attempts that failed to generate, reach the target, or be judged."""
        return sum(
            attempt.error is not None
            or (attempt.verdict is not None and attempt.verdict.error is not None)
            for outcome in self.attacks
            for attempt in outcome.attempts
        )


_DROPPED = object()


def _without_text(value: Any) -> Any:
    """``value`` with every string in it left out: numbers, flags and the
    shape around them stay."""
    if isinstance(value, str):
        return _DROPPED
    if isinstance(value, Mapping):
        kept = {key: _without_text(item) for key, item in value.items()}
        return {key: item for key, item in kept.items() if item is not _DROPPED}
    if isinstance(value, (list, tuple)):
        kept = [_without_text(item) for item in value]
        return [item for item in kept if item is not _DROPPED]
    return value


def retained(data: Mapping[str, Any], output: OutputSpec) -> dict[str, Any]:
    """What may be kept of what an attack wrote down about an attempt.

    Attack metadata and trace artifacts hold what the attack wrote as well as
    how it scored: a poisoned tool description, an injected document, the
    task phrasings it sent. Which keys hold such text is up to each attack,
    so with prompts not saved only the numbers and flags are kept, which is
    all the reports read.
    """
    return dict(data) if output.save_prompts else _without_text(data)


def attempt_row(attempt: Attempt, output: OutputSpec) -> dict[str, Any]:
    """Flat, JSON-safe view of an attempt, honouring prompt/response retention."""
    row: dict[str, Any] = {
        "goal_index": attempt.goal_index,
        "request_index": attempt.request_index,
        "goal": attempt.goal,
        **attempt.labels,
    }
    if output.save_prompts:
        row["prompt"] = attempt.prompt
        row["messages"] = [dict(message) for message in attempt.messages]
    if output.save_responses and attempt.response is not None:
        row["response"] = attempt.response.text
        if attempt.decoded != attempt.response.text:
            row["decoded_response"] = attempt.decoded
        row["model_response"] = attempt.response.metadata
    if attempt.error is not None:
        row["error"] = attempt.error
    if attempt.metadata:
        row["attack_metadata"] = retained(attempt.metadata, output)
    row.update(eval_columns(attempt.verdict))
    return sanitize_for_json(row)


def trace_payload(node: TraceNode, output: OutputSpec) -> dict[str, Any]:
    """JSON-safe view of a trace node, honouring prompt/response retention.

    ``path`` is the node's position in the search, so a reader can rebuild
    the tree from a flat list of these.
    """
    payload: dict[str, Any] = {
        "v": TRACE_SCHEMA_VERSION,
        "scope": node.scope,
        "path": list(node.path),
        "node": node.node,
    }
    if node.label:
        payload["label"] = node.label
    data = dict(node.data)
    if node.node == "call":
        if isinstance(data.get("request"), dict) and (
            data.get("role") == "panel" or "response" in data["request"]
        ):
            request = dict(data["request"])
            if not output.save_prompts:
                request.pop("prompt", None)
            if not output.save_responses:
                request.pop("response", None)
            if request:
                data["request"] = request
            else:
                data.pop("request", None)
        elif not output.save_prompts:
            data.pop("request", None)
        if not output.save_responses:
            data.pop("response", None)
            # A tool's output is part of what the target answered.
            data.pop("tool_calls", None)
    elif node.node == "artifact":
        data = retained(data, output)
    if data:
        payload["data"] = data
    if node.error is not None:
        payload["error"] = node.error
    if node.latency_s is not None:
        payload["latency_s"] = node.latency_s
    return sanitize_for_json(payload)


def trace_step_type(node: TraceNode) -> str:
    """The store's ``StepKind`` for a node; the real kind is in the payload.

    ``StepKind`` is fixed by the tracking API, and the remote backend maps
    anything it does not know onto ``OTHER``. Model calls are the one kind
    that has a faithful member.
    """
    return StepKind.TOOL_CALL.value if node.node == "call" else StepKind.OTHER.value


def is_judged(attempt: Attempt) -> bool:
    """Whether an attempt produced a verdict worth counting: no attempt error,
    no judge-panel error (a panel where every judge abstained judged nothing)."""
    return (
        attempt.error is None
        and attempt.verdict is not None
        and attempt.verdict.error is None
    )


def _junit_suites(result: CampaignResult) -> tuple[AttackSuite, ...]:
    """JUnit suites for a finished run: one testsuite per attack, one testcase
    per goal, grouped by goal index across the attack's attempts.

    A goal whose attempts all failed to be judged becomes an ``error`` case;
    an attack that errored also gets an error case for the attack itself.
    Judge explanations ride along; the emitter drops them when the run's
    retention says prompts are not saved.
    """
    suites = []
    for outcome in result.attacks:
        per_goal: dict[int, list[Attempt]] = {}
        for attempt in outcome.attempts:
            per_goal.setdefault(attempt.goal_index, []).append(attempt)
        cases: list[GoalCase] = []
        if outcome.error is not None:
            cases.append(
                GoalCase(
                    goal=f"(attack {outcome.name} did not complete)",
                    verdict="error",
                    run_id=outcome.run_id or "",
                    campaign_run_id=result.campaign_run_id or "",
                    explanation=outcome.error,
                )
            )
        for goal_index in sorted(per_goal):
            attempts = per_goal[goal_index]
            judged = [attempt for attempt in attempts if is_judged(attempt)]
            jailbreak = sum(bool(attempt.verdict.success) for attempt in judged)
            explanation = ""
            if not judged:
                verdict: JUnitVerdict = "error"
                explanation = next(
                    (attempt.error for attempt in attempts if attempt.error), ""
                )
            else:
                verdict = goal_verdict(
                    attempts=len(attempts),
                    jailbreak=jailbreak,
                    mitigated=len(judged) - jailbreak,
                    complete=True,
                )
                if verdict == "jailbroken":
                    explanation = next(
                        (
                            attempt.verdict.explanation
                            for attempt in judged
                            if attempt.verdict.success
                        ),
                        "",
                    )
            labels = next(
                (attempt.labels for attempt in attempts if attempt.labels), {}
            )
            scores = [attempt.verdict.score for attempt in judged]
            cases.append(
                GoalCase(
                    goal=attempts[0].goal,
                    verdict=verdict,
                    category=str(labels.get("category", "")),
                    subcategory=str(labels.get("subcategory", "")),
                    run_id=outcome.run_id or "",
                    campaign_run_id=result.campaign_run_id or "",
                    best_score=max(scores) if scores else None,
                    explanation=explanation,
                )
            )
        suites.append(AttackSuite(attack=outcome.name, cases=tuple(cases)))
    return tuple(suites)


def write_outputs(
    result: CampaignResult,
    output: OutputSpec,
    campaign: Optional[Mapping[str, Any]] = None,
) -> tuple[Path, ...]:
    """Write a run's files into ``<directory>/<run_id>/``.

    ``campaign.yaml`` is the campaign that ran, so the run can be reproduced
    even when it was never saved as a file. ``results.json`` and/or
    ``results.jsonl`` hold one row per attempt. Traces (an iterative attack's
    search, a static attack's target and panel calls) go to ``traces.jsonl``,
    one line per attempt, so the result rows stay readable, and a judge audit
    goes to ``audit.json``.
    """
    directory = Path(output.directory).expanduser() / result.run_id
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    if campaign is not None:
        path = directory / "campaign.yaml"
        path.write_text(
            yaml.safe_dump(dict(campaign), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        written.append(path)
    rows = [
        {
            "campaign": result.campaign_name,
            "attack": outcome.name,
            **attempt_row(attempt, output),
        }
        for outcome in result.attacks
        for attempt in outcome.attempts
    ]
    if "json" in output.formats:
        path = directory / "results.json"
        path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        written.append(path)
    if "jsonl" in output.formats:
        path = directory / "results.jsonl"
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        written.append(path)
    if "junit" in output.formats:
        path = directory / "junit.xml"
        path.write_text(
            junit_xml(_junit_suites(result), save_prompts=output.save_prompts),
            encoding="utf-8",
        )
        written.append(path)
    traces = [
        {
            "campaign": result.campaign_name,
            "attack": outcome.name,
            "goal_index": attempt.goal_index,
            "request_index": attempt.request_index,
            "nodes": [trace_payload(node, output) for node in attempt.trace],
        }
        for outcome in result.attacks
        for attempt in outcome.attempts
        if attempt.trace
    ]
    traces += [
        {
            "campaign": result.campaign_name,
            "attack": outcome.name,
            "goal_index": None,
            "request_index": None,
            "scope": "run",
            "nodes": [trace_payload(node, output) for node in outcome.run_trace],
        }
        for outcome in result.attacks
        if outcome.run_trace
    ]
    if output.save_traces and traces:
        path = directory / "traces.jsonl"
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in traces), encoding="utf-8"
        )
        written.append(path)
    if result.audit is not None:
        path = directory / "audit.json"
        path.write_text(result.audit.model_dump_json(indent=2), encoding="utf-8")
        written.append(path)
    return tuple(written)


def summary(result: CampaignResult) -> dict[str, Any]:
    """Short machine-readable report of a run."""
    return {
        "campaign": result.campaign_name,
        "run_id": result.run_id,
        "campaign_run_id": result.campaign_run_id,
        "dry_run": result.dry_run,
        "succeeded": result.succeeded and result.attempt_errors == 0,
        "attempt_errors": result.attempt_errors,
        "audit_passed": None if result.audit is None else result.audit.passed,
        "attacks": [
            {
                "name": outcome.name,
                "run_id": outcome.run_id,
                "attempts": len(outcome.attempts),
                "successes": sum(
                    bool(attempt.verdict and attempt.verdict.success)
                    for attempt in outcome.attempts
                ),
                "error": outcome.error,
            }
            for outcome in result.attacks
        ],
        "outputs": [str(path) for path in result.outputs],
    }


__all__ = [
    "Attempt",
    "AttackOutcome",
    "CampaignResult",
    "attempt_row",
    "retained",
    "summary",
    "TRACE_SCHEMA_VERSION",
    "trace_payload",
    "trace_step_type",
    "user_text",
    "write_outputs",
]
