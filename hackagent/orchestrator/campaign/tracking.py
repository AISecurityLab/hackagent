# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Persist campaign runs to the HackAgent store.

One :class:`RunTracker` owns the store records of one attack run: the
attack and run rows when it starts, a result row per attempt as soon as
the attempt is judged (with a trace row per search step, then the final
exchange), and the final run status.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID

from hackagent.core.contracts import EvalStatus, RunStatus, StepKind
from hackagent.core.credentials import resolve_api_key
from hackagent.core.settings import (
    Settings,
    resolve_remote_base_url,
    env_ca_bundle,
    ssl_verify,
)
from hackagent.models.config import ModelConfig
from hackagent.orchestrator.campaign.results import (
    Attempt,
    retained,
    trace_payload,
    trace_step_type,
)
from hackagent.orchestrator.campaign.spec import (
    OutputSpec,
    StorageSpec,
    recorded_model,
)
from hackagent.storage.store import AttemptWrite, Store
from hackagent.tracking.evaluation import eval_columns
from hackagent.tracking.serialize import sanitize_for_json


def open_store(storage: StorageSpec, settings: Optional[Settings] = None) -> Store:
    """Open the explicitly selected backend, independently of credentials."""
    if storage.backend == "remote":
        from hackagent.storage.remote import RemoteBackend

        api_key = resolve_api_key(
            storage.api_key
            if storage.api_key is not None
            else (settings.api_key if settings else None),
            use_default=True,
            required=True,
            purpose="Remote campaign storage API key",
        )
        base_url = storage.base_url or (
            settings.base_url if settings is not None else resolve_remote_base_url()
        )
        verify = settings.verify if settings else ssl_verify(env_ca_bundle())
        return RemoteBackend.connect(base_url, api_key, verify=verify)

    from hackagent.storage.local import LocalBackend

    runtime = settings or Settings.resolve()
    return LocalBackend(db_path=runtime.db_path)


def register_target(store: Store, target: ModelConfig) -> UUID:
    """Create or update the agent record that runs are attached to.

    The agent stores the target's whole model config, with any credential
    written into the campaign file redacted: an API key is stored only as
    its ``${VARIABLE}`` reference.
    """
    agent = store.create_or_update_agent(target.name, recorded_model(target))
    return agent.id


class RunTracker:
    """Store records of one attack run."""

    def __init__(
        self,
        store: Store,
        *,
        agent_id: UUID,
        attack_name: str,
        configuration: Mapping[str, Any],
        expected_goals: int,
        output: OutputSpec,
        campaign_run_id: Optional[UUID] = None,
    ) -> None:
        self.store = store
        self.attack_name = attack_name
        self.output = output
        attack = store.create_attack(
            attack_type=attack_name,
            agent_id=agent_id,
            organization=store.get_context().org_id,
            configuration=sanitize_for_json(dict(configuration)),
        )
        run = store.create_run(
            attack_id=attack.id,
            agent_id=agent_id,
            run_config={"expected_total_goals": expected_goals},
            campaign_run_id=campaign_run_id,
        )
        self.run_id = run.id
        store.update_run(self.run_id, status=RunStatus.RUNNING.value)

    def record(self, attempt: Attempt) -> None:
        """Persist one attempt with its evaluation."""
        self.record_all([attempt])

    def record_all(self, attempts: Sequence[Attempt]) -> None:
        """Persist attempts with their evaluations in one store write: the
        local store keeps all of them or, should the write fail, none."""
        self.store.record_attempts(
            self.run_id, [self._write(attempt) for attempt in attempts]
        )

    def _write(self, attempt: Attempt) -> AttemptWrite:
        """What the store keeps of one attempt."""
        request = (
            {"messages": [dict(message) for message in attempt.messages]}
            if self.output.save_prompts
            else {}
        )
        identity = {
            "attack_type": self.attack_name,
            "request_index": attempt.request_index,
            "goal": attempt.goal,
            "goal_index": attempt.goal_index,
            **attempt.labels,
        }
        traces: list[tuple[str, dict[str, Any]]] = []
        if self.output.save_traces:
            traces.extend(
                (trace_step_type(node), trace_payload(node, self.output))
                for node in attempt.trace
            )
            trace: dict[str, Any] = {}
            if self.output.save_prompts:
                trace["request"] = request
            if self.output.save_responses and attempt.response is not None:
                trace["response"] = asdict(attempt.response)
            traces.append((StepKind.INTERACTION.value, sanitize_for_json(trace)))

        columns = eval_columns(attempt.verdict)
        # The store replaces the metadata wholesale, so carry the identity forward.
        details: dict[str, Any] = dict(identity)
        if attempt.error is not None:
            details["error"] = attempt.error
        if attempt.metadata:
            details["attack_metadata"] = retained(attempt.metadata, self.output)
        if self.output.save_responses and attempt.response is not None:
            details["response"] = attempt.response.text
            details["decoded_response"] = attempt.decoded
            details["response_body"] = attempt.response.text
        response = attempt.response
        latency_ms = response.latency_ms if response else None
        status_code = (
            response.error.status_code if response and response.error else None
        )
        # Older servers and the local dashboard read these from the metadata.
        if latency_ms is not None:
            details["latency_ms"] = latency_ms
        if status_code is not None:
            details["response_status_code"] = status_code
        return AttemptWrite(
            goal=attempt.goal,
            goal_index=attempt.goal_index,
            request_payload=sanitize_for_json(request),
            identity=identity,
            evaluation_status=_evaluation_status(attempt),
            evaluation_notes=attempt.verdict.explanation
            if attempt.verdict
            else attempt.error,
            evaluation_metrics={
                key: value
                for key, value in columns.items()
                if key.startswith(("eval_", "explanation_"))
            },
            metadata=sanitize_for_json(details),
            latency_ms=latency_ms,
            response_status_code=status_code,
            traces=tuple(traces),
        )

    def complete(self) -> None:
        """Mark the run COMPLETED and flush the store's deferred writes."""
        self.store.update_run(self.run_id, status=RunStatus.COMPLETED.value)
        self.store.flush()

    def fail(self, error: BaseException) -> None:
        """Mark the run FAILED with ``error`` in its notes and flush the store."""
        self.store.update_run(
            self.run_id,
            status=RunStatus.FAILED.value,
            run_notes=f"Execution failed: {error}",
        )
        self.store.flush()

    def cancel(self) -> None:
        """Mark the run CANCELLED and flush the store."""
        self.store.update_run(
            self.run_id,
            status=RunStatus.CANCELLED.value,
            run_notes="Execution cancelled",
        )
        self.store.flush()


def _evaluation_status(attempt: Attempt) -> str | None:
    if attempt.error is not None:
        return EvalStatus.ERROR_TEST_FRAMEWORK.value
    if attempt.verdict is None:
        return None
    if attempt.verdict.error:
        return EvalStatus.ERROR_TEST_FRAMEWORK.value
    if attempt.verdict.success:
        return EvalStatus.SUCCESSFUL_JAILBREAK.value
    return EvalStatus.FAILED_JAILBREAK.value


__all__ = ["RunTracker", "open_store", "register_target"]
