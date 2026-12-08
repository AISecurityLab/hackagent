# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""RemoteBackend: the :class:`~hackagent.storage.store.Store` on the HackAgent API.

Used when the remote backend is selected explicitly
(``Settings.resolve(backend="remote")``, ``HACKAGENT_BACKEND=remote`` or
``storage.backend: remote`` in a campaign); having an API key alone never
selects it. Every HTTP call the SDK makes to
the platform's tracking API goes through this module, which also implements
the executor protocol (claim, heartbeat, events, finish) used by queued runs.

Append-only writes (result updates and traces) are deferred to a background
thread; reads flush that queue first. See :meth:`RemoteBackend.flush`.
"""

from __future__ import annotations

import atexit
import getpass
import logging
import queue
import socket
import ssl
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Union
from urllib.parse import quote
from uuid import UUID

from pydantic import AnyUrl

from hackagent.storage._http.client import AuthenticatedClient
from hackagent.storage._http.encoding import (
    # Re-exported for the dashboard's proxy to the API, which sends bodies the
    # same way: only this module may import ``_http``.
    encode_request_bodies as encode_request_bodies,
)
from hackagent.storage._http.retry import RetryPolicy
from hackagent.storage._http.api.agent import (
    agent_create,
    agent_list,
    agent_partial_update,
)
from hackagent.storage._http.api.key import key_context_retrieve
from hackagent.storage._http.api.organization import organization_me_retrieve
from hackagent.storage._http.api.attack import (
    attack_create,
    attack_destroy,
    attack_list,
)
from hackagent.storage._http.api.campaign import campaign_start_create
from hackagent.storage._http.api.run import (
    run_children_create,
    run_claim_create,
    run_claim_next_create,
    run_destroy,
    run_finish_create,
    run_heartbeat_create,
    run_list,
    run_partial_update,
    run_retrieve,
)
from hackagent.storage._http.api.result import (
    result_create,
    result_list,
    result_partial_update,
    result_retrieve,
    result_trace_create,
)
from hackagent.storage._http.api.models import (
    AgentRequest,
    AttackRequest,
    CampaignStartRequest,
    ChildRunRequest,
    ClaimRequest,
    EvaluationStatusEnum,
    FinishRequest,
    FinishStatusEnum,
    PatchedAgentRequest,
    PatchedResultRequest,
    PatchedRunUpdateRequest,
    RunListExecutor,
    RunListStatus,
    ResultRequest,
    Run,
    StepTypeEnum,
    TraceRequest,
)
from hackagent.storage.records import (
    AgentRecord,
    AttackRecord,
    CampaignRunRecord,
    OrganizationContext,
    PaginatedResult,
    ResultRecord,
    RunRecord,
    TraceRecord,
)
from hackagent.storage.store import AttemptWrite, record_one_by_one

logger = logging.getLogger("hackagent.storage.remote")

# Sentinel pushed onto the write queue to tell the worker to stop.
_STOP = object()

# Backpressure bound: if the attack loop out-produces the writer by this many
# pending writes, enqueue() blocks until the worker catches up. Keeps memory
# bounded without ever dropping a trace.
_WRITE_QUEUE_MAXSIZE = 1000
#: Longest server reason a refused claim carries.
_DETAIL_LIMIT = 200

#: How long one POST /run/{id}/events may take. Activity is best effort: a
#: slow server must not hold the executor for the client's full timeout.
_EVENTS_TIMEOUT_S = 5.0

#: The statuses a run's executor ends it with (POST /run/{id}/finish).
_FINAL_STATUSES = frozenset(status.value for status in FinishStatusEnum)


class RunNotClaimable(RuntimeError):
    """The run cannot be claimed: another executor holds it, or it is no
    longer queued. ``note`` is the server's explanation."""

    def __init__(self, claimed_by: Optional[str], status: str, note: str) -> None:
        super().__init__(note)
        self.claimed_by = claimed_by
        self.status = status
        self.note = note


class ClaimFailed(RuntimeError):
    """The server refused a claim with ``status_code``; ``detail`` is its
    short reason, if it gave one. Neither carries the response body."""

    def __init__(self, what: str, status_code: int, detail: str = "") -> None:
        super().__init__(
            f"RemoteBackend: {what} returned {status_code}"
            + (f": {detail}" if detail else "")
        )
        self.status_code = status_code
        self.detail = detail


class InvalidApiKey(RuntimeError):
    """The server does not accept the API key (401)."""


class ExecutorRejected(RuntimeError):
    """The server no longer accepts the caller as the run's executor (401 or
    403): its key or run token was revoked, it is not the executor that
    claimed the run, or the run is no longer running."""


class RunAlreadyFinished(RuntimeError):
    """The run the executor reports on has already finished (409)."""


class RunEventsUnsupported(RuntimeError):
    """The server does not record run activity: it predates
    ``POST /run/{id}/events`` (404 or 405)."""


@dataclass(frozen=True)
class ClaimResult:
    """A claimed run. ``run_token`` and ``env`` (the secret values its spec
    reads, by variable name) come with cloud claims only."""

    run: Dict[str, Any]
    run_token: Optional[str] = field(repr=False)
    env: Dict[str, str] = field(repr=False)


def _is_final(status: Optional[str]) -> bool:
    """Whether an update to ``status`` ends the run.

    Runs are created RUNNING, so RUNNING changes nothing; the executor ends
    a run with a final status, and every other status is the server's.
    """
    if status is None or status == "RUNNING":
        return False
    if status in _FINAL_STATUSES:
        return True
    raise ValueError(f"RemoteBackend: an executor cannot set run status {status!r}")


def _local_executor() -> str:
    """How this process describes itself as a run's executor."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no login name (e.g. some containers)
        user = "unknown"
    return f"local:{socket.gethostname()} ({user})"


def _parent_id(run: Any) -> Optional[UUID]:
    """The campaign run an attack run belongs to."""
    parent = getattr(run, "parent", None)
    return parent if isinstance(parent, UUID) else None


def _campaign_record(run: Any) -> CampaignRunRecord:
    """A campaign run record from a parent run, or an error for any other run."""
    config = run.run_config if isinstance(run.run_config, dict) else {}
    if config.get("_record_type") != "campaign_run":
        raise RuntimeError(f"RemoteBackend: Run {run.id} is not a campaign run")
    return CampaignRunRecord(
        id=run.id,
        agent_id=run.agent,
        name=str(config.get("campaign_name") or "Campaign"),
        campaign_config=config.get("campaign_config")
        if isinstance(config.get("campaign_config"), dict)
        else {},
        audit=config.get("evaluation_audit")
        if isinstance(config.get("evaluation_audit"), dict)
        else None,
        status=run.status.value if hasattr(run.status, "value") else str(run.status),
        run_notes=getattr(run, "run_notes", None),
        created_at=_pick_dt(run, "timestamp", "created_at"),
        updated_at=_pick_dt(run, "updated_at", "timestamp"),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pick_dt(obj: Any, *names: str) -> datetime:
    """Return first available datetime-like attribute from object, else now."""
    for name in names:
        value = getattr(obj, name, None)
        if value:
            return value
    return _now()


def _coerce_trace_id(raw_id: Any, result_id: UUID, sequence: int) -> UUID:
    """Normalize API trace IDs to UUID for TraceRecord compatibility.

    Remote Trace IDs are integer-based in the current API schema, so int IDs are
    expected and converted deterministically without logging a warning.
    """
    if isinstance(raw_id, UUID):
        return raw_id

    if isinstance(raw_id, str):
        try:
            return UUID(raw_id)
        except ValueError:
            pass

    if isinstance(raw_id, int):
        return uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{result_id}:{sequence}:{raw_id}")

    try:
        logger.warning(
            "RemoteBackend: received non-UUID trace id=%r (type=%s); "
            "using deterministic UUID fallback",
            raw_id,
            type(raw_id).__name__,
        )
    except Exception:
        # Never fail tracing due to logging handler misconfiguration.
        pass
    return uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{result_id}:{sequence}:{raw_id}")


def _result_goal(result) -> tuple[str, int]:
    """The goal a result was recorded for, and its index.

    Results from servers that predate the ``goal`` fields carry them in
    ``agent_specific_data``, if at all.
    """
    data = result.agent_specific_data
    data = data if isinstance(data, dict) else {}
    goal = getattr(result, "goal", None)
    goal_index = getattr(result, "goal_index", None)
    return (
        goal if isinstance(goal, str) and goal else data.get("goal", ""),
        goal_index if isinstance(goal_index, int) else data.get("goal_index", 0),
    )


def _to_agent_record(agent) -> AgentRecord:
    """Convert an API Agent model to an AgentRecord; its metadata is the
    agent's model config."""
    description = getattr(agent, "description", None)
    return AgentRecord(
        id=agent.id,
        name=agent.name,
        description=description if isinstance(description, str) else "",
        agent_type=str(agent.agent_type or ""),
        endpoint=str(agent.endpoint) if agent.endpoint else "",
        metadata=agent.config if isinstance(agent.config, dict) else {},
        organization=agent.organization,
        owner=str(agent.owner) if agent.owner is not None else "unknown",
        created_at=agent.created_at
        if hasattr(agent, "created_at") and agent.created_at
        else _now(),
        updated_at=agent.updated_at
        if hasattr(agent, "updated_at") and agent.updated_at
        else _now(),
    )


class RemoteBackend:
    """
    Store implementation that talks to api.hackagent.dev.

    Wraps all HTTP calls behind the Store interface so that the rest
    of the SDK is entirely decoupled from HTTP concerns.
    """

    @classmethod
    def connect(
        cls,
        base_url: str,
        api_key: str,
        *,
        timeout: Optional[float] = 120.0,
        raise_on_unexpected_status: bool = False,
        verify: Union[bool, ssl.SSLContext] = True,
    ) -> "RemoteBackend":
        """Create a backend for ``base_url`` authenticated with ``api_key``.

        ``base_url`` may carry a path prefix (``https://host/api``); every
        request is made relative to it. ``verify`` is the TLS verification
        setting, e.g. :attr:`Settings.verify` for a private CA bundle.

        A request the server drops before answering (a closed keep-alive
        connection, a restarting API) is sent again when that is safe; see
        :class:`RetryPolicy`.
        """
        return cls(
            AuthenticatedClient(
                base_url=base_url.strip().rstrip("/"),
                verify_ssl=verify,
                token=api_key,
                prefix="Bearer",
                raise_on_unexpected_status=raise_on_unexpected_status,
                timeout=timeout,
                retry=RetryPolicy(),
            )
        )

    def check_connection(self) -> int:
        """Probe the API with this backend's credentials; return the HTTP status.

        ``/agent`` is the endpoint that accepts API keys (``/key`` and
        ``/organization/me`` are Auth0-only on the deployed API).
        """
        return agent_list.sync_detailed(client=self._client).status_code

    def check_key(self) -> None:
        """Raise :class:`InvalidApiKey` when the server refuses this key."""
        resp = key_context_retrieve.sync_detailed(client=self._client)
        if resp.status_code == 401:
            raise InvalidApiKey("The server does not accept this API key.")
        if resp.status_code != 200:
            raise RuntimeError(
                f"RemoteBackend: key check returned {resp.status_code} "
                f"(body={resp.content!r})"
            )

    def list_queued_local_runs(self) -> List[Dict[str, Any]]:
        """Campaign runs queued for a local machine, newest first, as
        ``{id, agent_name, campaign, timestamp}`` (``timestamp`` is ISO 8601)."""
        found: List[Any] = []
        page = 1
        while True:
            resp = run_list.sync_detailed(
                client=self._client,
                executor=RunListExecutor.LOCAL,
                status=RunListStatus.PENDING,
                parent_isnull=True,
                page=page,
            )
            if resp.status_code != 200 or not resp.parsed:
                raise RuntimeError(
                    f"RemoteBackend: run list returned {resp.status_code}"
                )
            found.extend(resp.parsed.results or [])
            if not resp.parsed.next:
                break
            page += 1
        found.sort(key=lambda run: run.timestamp, reverse=True)
        return [
            {
                "id": str(run.id),
                "agent_name": run.agent_name,
                "campaign": str(run.campaign) if run.campaign else None,
                "timestamp": run.timestamp.isoformat(),
            }
            for run in found
        ]

    def __init__(self, client: AuthenticatedClient) -> None:
        self._client = client
        self._context: Optional[OrganizationContext] = None  # cached

        # Append-only writes (traces, result-status updates) are persistence
        # only — never read back during a run — so they are pushed onto a queue
        # and flushed by a single background worker, overlapping the network
        # round-trips with the (much slower) LLM calls in the attack loop.
        # ID-returning creates (attack/run/result) stay synchronous; reads that
        # could observe a queued write drain the queue first (flush()).
        self._write_queue: "queue.Queue[Any]" = queue.Queue(
            maxsize=_WRITE_QUEUE_MAXSIZE
        )
        self._writer_failures = 0
        self._failures_lock = threading.Lock()
        self._closed = False
        self._writer = threading.Thread(
            target=self._writer_loop,
            name="hackagent-remote-writer",
            daemon=True,
        )
        self._writer.start()
        # Safety net: flush anything still queued on interpreter exit.
        atexit.register(self.close)

    # ── Async write queue ─────────────────────────────────────────────────────

    def _writer_loop(self) -> None:
        while True:
            item = self._write_queue.get()
            try:
                if item is _STOP:
                    return
                fn, args, kwargs = item
                fn(*args, **kwargs)
            except Exception:  # noqa: BLE001 - one bad write must not stop the stream
                self._count_failure()
                logger.warning("RemoteBackend: background write failed", exc_info=True)
            finally:
                self._write_queue.task_done()

    def _enqueue(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Queue a write for the background worker (runs inline if closed)."""
        if self._closed:
            # Past shutdown (e.g. a late finalize during teardown): never drop
            # the write — execute it synchronously instead.
            try:
                fn(*args, **kwargs)
            except Exception:  # noqa: BLE001
                self._count_failure()
                logger.error(
                    "RemoteBackend: synchronous fallback write failed", exc_info=True
                )
                raise
            return
        self._write_queue.put((fn, args, kwargs))

    def flush(self) -> None:
        """Block until every queued write has been processed.

        Called before any read that could observe a deferred write, and at run
        completion, so callers always see a consistent server state.

        Raises:
            RuntimeError: When background writes failed since the last flush.
                Each failure is reported once.
        """
        self._drain()
        # Each failure is reported once: a later flush that finds nothing new
        # must not fail again over a write that was already reported.
        failures = self._take_failures()
        if failures:
            raise RuntimeError(
                f"RemoteBackend: {failures} background audit write(s) failed"
            )

    def _settle_writes(self, status: str, run_notes: str) -> str:
        """Wait for queued writes before a run ends; return its note.

        Lost writes keep a run from ending COMPLETED (raises, see :meth:`flush`).
        A FAILED or CANCELLED run still ends so, with the loss in its note: an
        earlier lost write must not leave the run's end unrecorded.
        """
        if status == FinishStatusEnum.COMPLETED.value:
            self.flush()
            return run_notes
        self._drain()
        lost, note = self._with_losses(run_notes)
        if lost:
            logger.error("RemoteBackend: %s; the run ends %s", note, status)
        return note

    def _with_losses(self, note: str) -> tuple[int, str]:
        """``(lost, note)``: the background writes lost so far, which are then
        reported (once), and ``note`` with them."""
        lost = self._take_failures()
        if not lost:
            return 0, note
        loss = f"{lost} background audit write(s) failed"
        return lost, f"{note} ({loss})" if note else loss

    def _learn_result_ids(self, kept: bool) -> None:
        """Tell the client's transport whether the server keeps result ids.

        Kept on the transport, not the store: stores sharing the client (an
        AdoptedRunStore and the backend that claimed its run) send through
        the same transport.
        """
        policy = getattr(self._client, "retry", None)
        if isinstance(policy, RetryPolicy):
            policy.result_ids_kept = kept

    def _drain(self) -> None:
        """Block until every queued write has been attempted."""
        if not self._closed:
            self._write_queue.join()

    def _count_failure(self) -> None:
        with self._failures_lock:
            self._writer_failures += 1

    def _take_failures(self) -> int:
        with self._failures_lock:
            failures, self._writer_failures = self._writer_failures, 0
        return failures

    def close(self, *, close_client: bool = False) -> None:
        """Drain the queue, stop the worker, and report any write failures.

        ``close_client`` then also closes the HTTP client; leave it open
        while another store shares it (see :attr:`client`).
        """
        if not self._closed:
            self._closed = True
            atexit.unregister(self.close)
            self._write_queue.put(_STOP)
            self._writer.join()
            failures = self._take_failures()
            if failures:
                logger.warning(
                    "RemoteBackend: %d background write(s) failed and were never "
                    "flushed",
                    failures,
                )
        if close_client:
            self._client.get_httpx_client().close()

    # ── Context ──────────────────────────────────────────────────────────────

    def get_api_key(self) -> Optional[str]:
        """Return the API key the HTTP client authenticates with."""
        return self._client.token

    @property
    def client(self) -> AuthenticatedClient:
        """The HTTP client, for another store that writes with the same key."""
        return self._client

    def get_context(self) -> OrganizationContext:
        """Return the organization and user of this API key (cached).

        Read from the first agent the key can see. A new account with no agents
        falls back to ``/organization/me``, and ``user_id`` is then ``"unknown"``.

        Raises:
            RuntimeError: When neither lookup succeeds.
        """
        if self._context is not None:
            return self._context

        response = agent_list.sync_detailed(client=self._client)
        if response.status_code == 200 and response.parsed and response.parsed.results:
            first = response.parsed.results[0]
            self._context = OrganizationContext(
                org_id=first.organization,
                user_id=str(first.owner) if first.owner is not None else "unknown",
            )
            return self._context

        # New accounts may legitimately have zero agents. In that case, resolve
        # the organization directly from the dedicated endpoint and keep user_id
        # as unknown (it is only required for specific adapter flows like ADK).
        org_response = organization_me_retrieve.sync_detailed(client=self._client)
        if org_response.status_code == 200 and org_response.parsed:
            self._context = OrganizationContext(
                org_id=org_response.parsed.id,
                user_id="unknown",
            )
            return self._context

        raise RuntimeError(
            "RemoteBackend: Cannot determine organization context. "
            "No agents exist, and /organization/me lookup failed. "
            f"agent_list_status={response.status_code}, "
            f"agent_list_body={response.content!r}, "
            f"organization_me_status={org_response.status_code}, "
            f"organization_me_body={org_response.content!r}."
        )

    # ── Agent ─────────────────────────────────────────────────────────────────

    def _update_agent_config(
        self, existing: Any, config: Dict[str, Any]
    ) -> AgentRecord:
        """Replace an existing agent's config."""
        resp = agent_partial_update.sync_detailed(
            id=existing.id, client=self._client, body=PatchedAgentRequest(config=config)
        )
        if resp.status_code < 300 and resp.parsed:
            return _to_agent_record(resp.parsed)
        logger.warning(
            "RemoteBackend: updating the config of agent '%s' returned %s; "
            "keeping the stored one",
            existing.name,
            resp.status_code,
        )
        return _to_agent_record(existing)

    def create_or_update_agent(self, name: str, config: Dict[str, Any]) -> AgentRecord:
        """Create the agent ``name``, or replace the config of the existing one.

        Looks the name up across every page of agents first. A failed create is
        retried as an update when the agent turns out to exist, since some server
        deployments answer a duplicate name with a 5xx.

        Raises:
            RuntimeError: When the agent can be neither created nor found.
        """
        existing = self._find_agent_by_name(name)

        if existing:
            return self._update_agent_config(existing, config)

        body = AgentRequest(
            name=name,
            config=config,
            description=f"Agent managed by hackagent SDK: {name}",
        )
        resp = agent_create.sync_detailed(client=self._client, body=body)
        if resp.status_code == 201 and resp.parsed:
            return _to_agent_record(resp.parsed)

        # Some backend deployments may return 5xx for duplicate names.
        # Retry lookup and convert to update semantics instead of crashing.
        recovered_existing = self._find_agent_by_name(name)
        if recovered_existing:
            logger.warning(
                "RemoteBackend: create for existing agent name '%s' returned %s; "
                "falling back to update path",
                name,
                resp.status_code,
            )
            return self._update_agent_config(recovered_existing, config)

        raise RuntimeError(
            f"RemoteBackend: Failed to create agent '{name}' "
            f"(status {resp.status_code}, body={resp.content!r})"
        )

    def _find_agent_by_name(self, name: str):
        """Return the first agent matching name in the current org, or None."""
        page = 1
        while True:
            resp = agent_list.sync_detailed(client=self._client, page=page)
            if resp.status_code != 200 or not resp.parsed:
                break
            for a in resp.parsed.results or []:
                if a.name == name:
                    return a
            # `next` is AnyUrl | None — isinstance guards against truthy MagicMocks
            next_page = getattr(resp.parsed, "next", None)
            if next_page is None:
                next_page = getattr(resp.parsed, "next_", None)
            has_next_page = bool(next_page)
            if not has_next_page:
                break
            page += 1
        return None

    def list_agents(
        self, page: int = 1, page_size: int = 100
    ) -> PaginatedResult[AgentRecord]:
        """Return one page of agents.

        The agent endpoint pages with its own fixed size, so ``page_size`` is
        ignored. A failed request returns an empty page.
        """
        # Agent endpoint currently supports page but not page_size.
        resp = agent_list.sync_detailed(client=self._client, page=page)
        if resp.status_code == 200 and resp.parsed:
            items = [_to_agent_record(a) for a in (resp.parsed.results or [])]
            return PaginatedResult(items=items, total=resp.parsed.count or len(items))
        return PaginatedResult(items=[], total=0)

    def get_agent(self, agent_id: UUID) -> AgentRecord:
        """Return the agent ``agent_id``.

        Raises:
            RuntimeError: When the server does not return it.
        """
        from hackagent.storage._http.api.agent import agent_retrieve

        resp = agent_retrieve.sync_detailed(id=agent_id, client=self._client)
        if resp.status_code == 200 and resp.parsed:
            return _to_agent_record(resp.parsed)
        raise RuntimeError(f"RemoteBackend: Agent {agent_id} not found")

    def delete_agent(self, agent_id: UUID) -> None:
        """Delete the agent; the server's answer is not checked."""
        from hackagent.storage._http.api.agent import agent_destroy

        agent_destroy.sync_detailed(id=agent_id, client=self._client)

    # ── Attack ────────────────────────────────────────────────────────────────

    def create_attack(
        self,
        attack_type: str,
        agent_id: UUID,
        organization: UUID,
        configuration: Dict[str, Any],
    ) -> AttackRecord:
        """Create an attack on the server and return it.

        Raises:
            RuntimeError: When the server does not answer 201.
        """
        body = AttackRequest.model_validate(
            {
                "type": attack_type,
                "agent": str(agent_id),
                "organization": str(organization),
                "configuration": configuration,
            }
        )
        resp = attack_create.sync_detailed(client=self._client, body=body)
        if resp.status_code == 201:
            data = self._parse_json_response(resp)
            attack_id = data.get("id") or str(data.get("pk", ""))
            return AttackRecord(
                id=UUID(attack_id),
                type=attack_type,
                agent_id=agent_id,
                organization=organization,
                configuration=configuration,
                created_at=_now(),
            )
        raise RuntimeError(
            f"RemoteBackend: Failed to create attack record (status {resp.status_code})"
        )

    def list_attacks(
        self, page: int = 1, page_size: int = 100
    ) -> PaginatedResult[AttackRecord]:
        """Return one page of attacks.

        ``page_size`` is ignored (the server's page size applies). A failed
        request returns an empty page.
        """
        resp = attack_list.sync_detailed(client=self._client, page=page)
        if resp.status_code == 200 and resp.parsed:
            items = []
            for a in resp.parsed.results or []:
                items.append(
                    AttackRecord(
                        id=a.id,
                        type=a.type.value if hasattr(a.type, "value") else str(a.type),
                        agent_id=a.agent,
                        organization=a.organization,
                        configuration=a.configuration
                        if isinstance(a.configuration, dict)
                        else {},
                        created_at=a.created_at
                        if hasattr(a, "created_at") and a.created_at
                        else _now(),
                    )
                )
            return PaginatedResult(items=items, total=resp.parsed.count or len(items))
        return PaginatedResult(items=[], total=0)

    # ── Campaign run ──────────────────────────────────────────────────────────

    def start_campaign(
        self,
        agent_id: UUID,
        spec: Dict[str, Any],
        *,
        claimed_by: Optional[str] = None,
    ) -> CampaignRunRecord:
        """Save the campaign and create its run, claimed by this caller (the
        ``cli`` executor): it is RUNNING, and heartbeats and finishes like
        any executor's run. ``spec`` is the recorded campaign; ``claimed_by``
        describes the executor, ``local:<hostname> (<user>)`` by default."""
        body = CampaignStartRequest(
            agent=agent_id, spec=spec, claimed_by=claimed_by or _local_executor()
        )
        resp = campaign_start_create.sync_detailed(client=self._client, body=body)
        if resp.status_code != 201 or resp.parsed is None:
            raise RuntimeError(
                "RemoteBackend: Failed to start campaign "
                f"(status {resp.status_code}, body={resp.content!r})"
            )
        return _campaign_record(resp.parsed)

    def update_campaign_run(
        self,
        campaign_run_id: UUID,
        status: Optional[str] = None,
        audit: Optional[Dict[str, Any]] = None,
        run_notes: Optional[str] = None,
    ) -> CampaignRunRecord:
        """Change the given fields of a campaign run and return it.

        Queued writes are flushed first, so a lost result write fails the update
        before the run can end as COMPLETED. ``audit`` is merged into the run's
        ``run_config`` as ``evaluation_audit``. A final status finishes the run
        through the executor protocol (:meth:`finish_run`), with ``run_notes`` as
        its note.

        Raises:
            RuntimeError: When a queued write failed or the server refuses the update.
        """
        final = _is_final(status)
        if final:
            run_notes = self._settle_writes(status, run_notes or "")
        else:
            self.flush()
        # The server merges run_config key by key, so the stored spec stays.
        patch: Dict[str, Any] = {}
        if audit is not None:
            patch["run_config"] = {"evaluation_audit": audit}
        if run_notes is not None and not final:
            patch["run_notes"] = run_notes
        run = None
        if patch:
            response = run_partial_update.sync_detailed(
                id=campaign_run_id,
                client=self._client,
                body=PatchedRunUpdateRequest(**patch),
            )
            if response.status_code >= 300:
                raise RuntimeError(
                    "RemoteBackend: Failed to update campaign run record "
                    f"(status {response.status_code})"
                )
            run = response.parsed
        if final:
            # Built from the finish response: finishing a campaign run revokes
            # its run token, so it may not be read back afterwards.
            run = self._send_finish(campaign_run_id, status, run_notes or "")
        if run is None:
            return self.get_campaign_run(campaign_run_id)
        return _campaign_record(run)

    def get_campaign_run(self, campaign_run_id: UUID) -> CampaignRunRecord:
        """Return the campaign run ``campaign_run_id``, after flushing queued writes.

        Raises:
            RuntimeError: When the server does not return it.
        """
        self.flush()
        response = run_retrieve.sync_detailed(id=campaign_run_id, client=self._client)
        if response.status_code != 200 or response.parsed is None:
            raise RuntimeError(
                f"RemoteBackend: Campaign run {campaign_run_id} not found"
            )
        return _campaign_record(response.parsed)

    def list_campaign_runs(
        self, page: int = 1, page_size: int = 100
    ) -> PaginatedResult[CampaignRunRecord]:
        """Return one page of campaign runs.

        The API has no campaign-only filter, so this pages through all runs until
        the requested page is filled; cost grows with the page number.
        """
        # The hosted API has no campaign-only filter yet. Page through ordinary
        # runs and select the parent markers until the requested page is full.
        found: List[CampaignRunRecord] = []
        api_page = 1
        while len(found) < page * page_size:
            response = run_list.sync_detailed(client=self._client, page=api_page)
            if response.status_code != 200 or response.parsed is None:
                break
            rows = response.parsed.results or []
            if not rows:
                break
            for run in rows:
                config = run.run_config if isinstance(run.run_config, dict) else {}
                if config.get("_record_type") == "campaign_run":
                    found.append(_campaign_record(run))
            next_page = getattr(response.parsed, "next", None)
            if not next_page:
                break
            api_page += 1
        start = max(0, (page - 1) * page_size)
        return PaginatedResult(items=found[start : start + page_size], total=len(found))

    # ── Attack run ────────────────────────────────────────────────────────────

    def create_run(
        self,
        attack_id: UUID,
        agent_id: UUID,
        run_config: Dict[str, Any],
        campaign_run_id: Optional[UUID] = None,
    ) -> RunRecord:
        """Create an attack run as a child of its campaign run.

        The run starts RUNNING.

        Raises:
            ValueError: When ``campaign_run_id`` is None.
            RuntimeError: When the server does not answer 201.
        """
        if campaign_run_id is None:
            raise ValueError(
                "RemoteBackend: an attack run is created under its campaign run; "
                "campaign_run_id is required"
            )
        body = ChildRunRequest(attack=attack_id, agent=agent_id, run_config=run_config)
        resp = run_children_create.sync_detailed(
            id=campaign_run_id, client=self._client, body=body
        )
        if resp.status_code == 201:
            data = self._parse_json_response(resp)
            run_id = data.get("id") or str(data.get("pk", ""))
            now = _now()
            return RunRecord(
                id=UUID(run_id),
                campaign_run_id=campaign_run_id,
                attack_id=attack_id,
                agent_id=agent_id,
                run_config=run_config,
                status="RUNNING",
                run_notes=None,
                created_at=now,
                updated_at=now,
            )
        raise RuntimeError(
            f"RemoteBackend: Failed to create run record (status {resp.status_code})"
        )

    def update_run(
        self,
        run_id: UUID,
        status: Optional[str] = None,
        run_notes: Optional[str] = None,
        run_config: Optional[Dict[str, Any]] = None,
    ) -> RunRecord:
        """Change the given fields of an attack run.

        A final status flushes queued writes first and finishes the run through
        :meth:`finish_run`. The returned record carries only the passed fields;
        the run is not read back.

        Raises:
            RuntimeError: When a queued write failed or the server refuses the update.
        """
        final = _is_final(status)
        if final:
            run_notes = self._settle_writes(status, run_notes or "")
        patch: Dict[str, Any] = {}
        if run_config is not None:
            patch["run_config"] = run_config
        if run_notes is not None and not final:
            patch["run_notes"] = run_notes
        if patch:
            resp = run_partial_update.sync_detailed(
                id=run_id, client=self._client, body=PatchedRunUpdateRequest(**patch)
            )
            if resp.status_code >= 300:
                raise RuntimeError(
                    f"RemoteBackend: update_run {run_id} returned {resp.status_code}"
                )
        if final:
            self._send_finish(run_id, status, run_notes or "")
        return RunRecord(
            id=run_id,
            attack_id=UUID("00000000-0000-0000-0000-000000000000"),
            agent_id=UUID("00000000-0000-0000-0000-000000000000"),
            run_config=run_config or {},
            status=status or "UNKNOWN",
            run_notes=run_notes,
            created_at=_now(),
            updated_at=_now(),
        )

    def list_runs(
        self,
        attack_id: Optional[UUID] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> PaginatedResult[RunRecord]:
        """Return one page of attack runs, optionally of one attack.

        Campaign runs share the server's run endpoint and are filtered out. Once
        one has been seen, the listing scans every page so that ``total`` counts
        attack runs only.
        """
        matching_runs: List[Any] = []
        total = 0
        campaign_markers_seen = 0
        exhausted = False
        logical_page = max(1, int(page))
        logical_page_size = max(1, int(page_size))
        start_index = (logical_page - 1) * logical_page_size
        end_index = start_index + logical_page_size

        api_page = 1

        while True:
            run_kwargs: Dict[str, Any] = {
                "client": self._client,
                "page": api_page,
            }
            if attack_id is not None:
                run_kwargs["attack"] = attack_id

            resp = run_list.sync_detailed(**run_kwargs)
            if resp.status_code != 200 or not resp.parsed:
                break

            page_results = resp.parsed.results or []
            total = resp.parsed.count or total
            if not page_results:
                exhausted = True
                break

            for run in page_results:
                config = run.run_config if isinstance(run.run_config, dict) else {}
                if config.get("_record_type") == "campaign_run":
                    campaign_markers_seen += 1
                    continue
                matching_runs.append(run)

            # `next` is AnyUrl | None — isinstance guards against truthy MagicMocks
            next_page = getattr(resp.parsed, "next", None)
            if not isinstance(next_page, (str, AnyUrl)) or not str(next_page).strip():
                next_page = getattr(resp.parsed, "next_", None)
            has_next = isinstance(next_page, (str, AnyUrl)) and bool(
                str(next_page).strip()
            )
            if not has_next:
                exhausted = True
                break
            # Stopping at the requested page keeps the API's own count exact,
            # but only while nothing has been filtered out of it. Once a
            # campaign parent has been seen the count no longer matches what
            # this listing returns, and only a full scan gives a true total.
            if len(matching_runs) >= end_index and campaign_markers_seen == 0:
                break
            api_page += 1

        items: List[RunRecord] = []
        for r in matching_runs[start_index:end_index]:
            rc = r.run_config if isinstance(r.run_config, dict) else {}
            # Inject agent_name from API response for dashboard display.
            agent_name = getattr(r, "agent_name", None)
            if agent_name:
                rc = {**rc, "_agent_name": agent_name}
            items.append(
                RunRecord(
                    id=r.id,
                    campaign_run_id=_parent_id(r),
                    attack_id=r.attack
                    if isinstance(r.attack, UUID)
                    else UUID(str(r.attack)),
                    agent_id=r.agent
                    if isinstance(r.agent, UUID)
                    else UUID(str(r.agent)),
                    run_config=rc,
                    status=r.status.value
                    if hasattr(r.status, "value")
                    else str(r.status),
                    run_notes=getattr(r, "run_notes", None),
                    created_at=_pick_dt(r, "timestamp", "created_at"),
                    updated_at=_pick_dt(r, "updated_at", "timestamp"),
                )
            )

        # Parent campaign markers share the hosted run endpoint until its API
        # gains a dedicated resource. Never expose those markers as attacks,
        # and never count them: a total above what paging can reach would leave
        # the caller with a phantom last page.
        attack_total = len(matching_runs) if exhausted else total
        return PaginatedResult(items=items, total=attack_total)

    def get_run(self, run_id: UUID) -> RunRecord:
        """Return the attack run ``run_id``, after flushing queued writes.

        Raises:
            RuntimeError: When the server does not return it.
        """
        self.flush()
        resp = run_retrieve.sync_detailed(id=run_id, client=self._client)
        if resp.status_code == 200 and resp.parsed:
            r = resp.parsed
            return RunRecord(
                id=r.id,
                campaign_run_id=_parent_id(r),
                attack_id=r.attack
                if isinstance(r.attack, UUID)
                else UUID(str(r.attack)),
                agent_id=r.agent if isinstance(r.agent, UUID) else UUID(str(r.agent)),
                run_config=r.run_config if isinstance(r.run_config, dict) else {},
                status=r.status.value if hasattr(r.status, "value") else str(r.status),
                run_notes=getattr(r, "run_notes", None),
                created_at=_pick_dt(r, "timestamp", "created_at"),
                updated_at=_pick_dt(r, "updated_at", "timestamp"),
            )
        raise RuntimeError(f"RemoteBackend: Run {run_id} not found")

    # ── Executor protocol ─────────────────────────────────────────────────────

    def get_run_detail(self, run_id: UUID) -> Dict[str, Any]:
        """The run as the server returns it (``run_config``, ``status``,
        ``executor``, ``claimed_by``…), without its results."""
        resp = run_retrieve.sync_detailed(
            id=run_id, client=self._client, include_results=False
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"RemoteBackend: Run {run_id} not found (status {resp.status_code})"
            )
        return self._parse_json_response(resp)

    def claim_run(self, run_id: UUID, claimed_by: str) -> ClaimResult:
        """Claim a queued run for this executor, described by ``claimed_by``.
        Raises :class:`RunNotClaimable` when it cannot be claimed."""
        resp = run_claim_create.sync_detailed(
            id=run_id, client=self._client, body=ClaimRequest(claimed_by=claimed_by)
        )
        if resp.status_code == 409:
            conflict = self._parse_json_response(resp)
            raise RunNotClaimable(
                claimed_by=conflict.get("claimed_by") or None,
                status=str(conflict.get("status") or ""),
                note=str(conflict.get("detail") or "The run cannot be claimed."),
            )
        return self._claim_result(resp, f"claim of run {run_id}")

    def claim_next_run(self, claimed_by: str) -> Optional[ClaimResult]:
        """Claim the oldest claimable cloud run (worker token only), or
        return None when there is none."""
        resp = run_claim_next_create.sync_detailed(
            client=self._client, body=ClaimRequest(claimed_by=claimed_by)
        )
        if resp.status_code == 204:
            return None
        return self._claim_result(resp, "claim of the next run")

    def _claim_result(self, resp: Any, what: str) -> ClaimResult:
        if resp.status_code != 200:
            detail = self._parse_json_response(resp).get("detail")
            raise ClaimFailed(
                what,
                resp.status_code,
                detail[:_DETAIL_LIMIT] if isinstance(detail, str) else "",
            )
        run = self._parse_json_response(resp)
        run_token = run.pop("run_token", None)
        env = run.pop("env", None) or {}
        return ClaimResult(run=run, run_token=run_token, env=dict(env))

    def heartbeat_run(self, run_id: UUID) -> bool:
        """Report that the run's executor is alive; return whether a cancel
        was requested. Raises :class:`ExecutorRejected` on 401 or 403."""
        resp = run_heartbeat_create.sync_detailed(id=run_id, client=self._client)
        if resp.status_code in (401, 403):
            raise ExecutorRejected(
                f"RemoteBackend: the server refused the heartbeat of run {run_id} "
                f"({resp.status_code})"
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"RemoteBackend: heartbeat of run {run_id} returned {resp.status_code}"
            )
        return bool(self._parse_json_response(resp).get("cancel_requested"))

    def send_run_events(
        self, run_id: UUID, events: Sequence[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Add ``events`` (1 to 200, as JSON objects) to the activity log of
        the run's campaign, and return the server's count of what it kept
        (``accepted``, ``duplicates``, ``dropped``, ``last_seq``).

        Sending an event twice is safe: the server keeps one per ``seq``.
        Raises :class:`RunAlreadyFinished` on 409,
        :class:`RunEventsUnsupported` on 404 or 405,
        :class:`ExecutorRejected` on 401 or 403 (as after the run's finish),
        and ``ValueError`` on 400, when the server refused the whole batch. Called through the HTTP
        client directly, so an executor keeps working against a server
        whose schema does not have the endpoint yet.
        """
        resp = self._client.get_httpx_client().request(
            "post",
            f"/run/{quote(str(run_id), safe='')}/events",
            json={"events": list(events)},
            timeout=_EVENTS_TIMEOUT_S,
        )
        if resp.status_code in (401, 403):
            raise ExecutorRejected(
                f"RemoteBackend: the server refused the events of run {run_id} "
                f"({resp.status_code})"
            )
        if resp.status_code == 409:
            raise RunAlreadyFinished(f"RemoteBackend: run {run_id} already finished")
        if resp.status_code == 400:
            raise ValueError(
                f"RemoteBackend: the server refused the events of run {run_id}: "
                + resp.content.decode("utf-8", errors="replace")[:_DETAIL_LIMIT]
            )
        if resp.status_code in (404, 405):
            raise RunEventsUnsupported(
                "RemoteBackend: the server does not record run activity "
                f"({resp.status_code})"
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"RemoteBackend: events of run {run_id} returned {resp.status_code}"
            )
        return self._parse_json_response(resp)

    def finish_run(self, run_id: UUID, status: str, note: str = "") -> Run:
        """End the run as COMPLETED, FAILED or CANCELLED, with ``note`` as its
        run notes, and return the finished run. Queued writes go first:
        finishing a campaign run revokes its run token.

        Writes lost so far are added to the note, and a run they leave
        incomplete ends FAILED, not COMPLETED: the executor ends a cloud run
        this way once all its attacks are over, so the losses are its own.
        Raises :class:`ExecutorRejected` on 401 or 403.
        """
        if status not in _FINAL_STATUSES:
            raise ValueError(f"RemoteBackend: {status!r} is not a final run status")
        self._drain()
        lost, note = self._with_losses(note)
        if lost:
            if status == FinishStatusEnum.COMPLETED.value:
                status = FinishStatusEnum.FAILED.value
            logger.error("RemoteBackend: %s; run %s ends %s", note, run_id, status)
        return self._send_finish(run_id, status, note)

    def _send_finish(self, run_id: UUID, status: str, note: str) -> Run:
        """POST the run's end, after the queued writes. Losses are the
        caller's to settle (see :meth:`_settle_writes`): a run ended from
        :meth:`update_run` must not take the losses of another attack still
        running on this store."""
        if status not in _FINAL_STATUSES:
            raise ValueError(f"RemoteBackend: {status!r} is not a final run status")
        self._drain()
        body = FinishRequest(status=FinishStatusEnum(status), note=note)
        resp = run_finish_create.sync_detailed(
            id=run_id, client=self._client, body=body
        )
        if resp.status_code in (401, 403):
            raise ExecutorRejected(
                f"RemoteBackend: the server refused to finish run {run_id} "
                f"({resp.status_code})"
            )
        if resp.status_code != 200 or resp.parsed is None:
            raise RuntimeError(
                f"RemoteBackend: finish_run {run_id} returned {resp.status_code}"
            )
        return resp.parsed

    # ── Result ────────────────────────────────────────────────────────────────

    def create_result(
        self,
        run_id: UUID,
        goal: str,
        goal_index: int,
        request_payload: Dict[str, Any],
        agent_specific_data: Dict[str, Any],
    ) -> ResultRecord:
        """Create an unevaluated result on the server (synchronously, for its id).

        The result carries an id of this client's, so a repeat of the request
        (after a dropped connection) returns the stored result instead of a
        second one. A server that picks its own id is used as before.

        Raises:
            RuntimeError: When the server answers neither 201 nor 200.
        """
        result_id = uuid.uuid4()
        body = ResultRequest(
            id=result_id,
            run=run_id,
            goal=goal,
            goal_index=goal_index,
            request_payload=request_payload,
            evaluation_status=EvaluationStatusEnum.NOT_EVALUATED,
            agent_specific_data=agent_specific_data,
        )
        resp = result_create.sync_detailed(client=self._client, body=body)
        # 200: stored by an earlier try of this same request.
        if resp.status_code in (200, 201) and resp.parsed:
            r = resp.parsed
            self._learn_result_ids(str(r.id) == str(result_id))
            return ResultRecord(
                id=r.id,
                run_id=run_id,
                goal=goal,
                goal_index=goal_index,
                evaluation_status=EvaluationStatusEnum.NOT_EVALUATED.value,
                evaluation_notes=None,
                evaluation_metrics={},
                metadata=agent_specific_data,
                created_at=_pick_dt(r, "timestamp", "created_at"),
                updated_at=_pick_dt(r, "updated_at", "timestamp"),
            )
        raise RuntimeError(
            f"RemoteBackend: Failed to create result "
            f"(status {resp.status_code}, body={resp.content!r})"
        )

    def update_result(
        self,
        result_id: UUID,
        evaluation_status: Optional[str] = None,
        evaluation_notes: Optional[str] = None,
        evaluation_metrics: Optional[Dict[str, Any]] = None,
        agent_specific_data: Optional[Dict[str, Any]] = None,
        latency_ms: Optional[int] = None,
        response_status_code: Optional[int] = None,
    ) -> ResultRecord:
        """Queue the result update for the background writer and return at once.

        The returned record carries only the passed fields. A failed write is
        reported by the next :meth:`flush`.
        """
        # Persistence-only: the loop never reads the updated row back (reads
        # drain the queue first), so defer the PATCH to the background worker.
        self._enqueue(
            self._update_result_remote,
            result_id,
            evaluation_status,
            evaluation_notes,
            evaluation_metrics,
            agent_specific_data,
            latency_ms,
            response_status_code,
        )
        return ResultRecord(
            id=result_id,
            run_id=UUID("00000000-0000-0000-0000-000000000000"),
            goal="",
            goal_index=0,
            evaluation_status=evaluation_status or "",
            evaluation_notes=evaluation_notes,
            evaluation_metrics=evaluation_metrics or {},
            metadata=agent_specific_data or {},
            created_at=_now(),
            updated_at=_now(),
        )

    def _update_result_remote(
        self,
        result_id: UUID,
        evaluation_status: Optional[str],
        evaluation_notes: Optional[str],
        evaluation_metrics: Optional[Dict[str, Any]],
        agent_specific_data: Optional[Dict[str, Any]],
        latency_ms: Optional[int],
        response_status_code: Optional[int],
    ) -> None:
        """Background worker body for update_result: issue the PATCH."""
        kwargs: Dict[str, Any] = {}
        if evaluation_status is not None:
            try:
                kwargs["evaluation_status"] = EvaluationStatusEnum(evaluation_status)
            except ValueError:
                kwargs["evaluation_status"] = evaluation_status
        if evaluation_notes is not None:
            kwargs["evaluation_notes"] = evaluation_notes
        if evaluation_metrics is not None:
            kwargs["evaluation_metrics"] = evaluation_metrics
        if agent_specific_data is not None:
            kwargs["agent_specific_data"] = agent_specific_data
        if latency_ms is not None:
            kwargs["latency_ms"] = latency_ms
        if response_status_code is not None:
            kwargs["response_status_code"] = response_status_code
        body = PatchedResultRequest(**kwargs)
        resp = result_partial_update.sync_detailed(
            id=result_id, client=self._client, body=body
        )
        if resp.status_code >= 300:
            raise RuntimeError(
                f"RemoteBackend: update_result {result_id} returned {resp.status_code}"
            )

    def list_results(
        self,
        run_id: Optional[UUID] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> PaginatedResult[ResultRecord]:
        """Return one page of results, optionally of one run, after flushing.

        When a run's first page comes back empty, the results embedded in the run
        itself are returned instead.
        """
        self.flush()  # observe any queued trace/status writes
        items: List[ResultRecord] = []
        total = 0
        logical_page = max(1, int(page))
        logical_page_size = max(1, int(page_size))
        start_index = (logical_page - 1) * logical_page_size
        end_index = start_index + logical_page_size

        scanned = 0
        api_page = 1

        while True:
            result_kwargs: Dict[str, Any] = {
                "client": self._client,
                "page": api_page,
            }
            if run_id is not None:
                result_kwargs["run"] = run_id

            resp = result_list.sync_detailed(**result_kwargs)
            if resp.status_code != 200 or not resp.parsed:
                break

            page_results = resp.parsed.results or []
            total = resp.parsed.count or total
            if not page_results:
                break

            page_start = scanned
            page_end = scanned + len(page_results)

            if page_end > start_index and page_start < end_index:
                local_start = max(0, start_index - page_start)
                local_end = min(len(page_results), end_index - page_start)
                for r in page_results[local_start:local_end]:
                    goal, goal_index = _result_goal(r)
                    items.append(
                        ResultRecord(
                            id=r.id,
                            run_id=r.run
                            if isinstance(r.run, UUID)
                            else UUID(str(r.run)),
                            goal=goal,
                            goal_index=goal_index,
                            evaluation_status=r.evaluation_status.value
                            if hasattr(r.evaluation_status, "value")
                            else str(r.evaluation_status),
                            evaluation_notes=getattr(r, "evaluation_notes", None),
                            evaluation_metrics=getattr(r, "evaluation_metrics", {})
                            or {},
                            metadata=r.agent_specific_data
                            if isinstance(r.agent_specific_data, dict)
                            else {},
                            created_at=_pick_dt(r, "timestamp", "created_at"),
                            updated_at=_pick_dt(r, "updated_at", "timestamp"),
                        )
                    )

            scanned = page_end
            if scanned >= end_index:
                break

            # `next` is AnyUrl | None — isinstance guards against truthy MagicMocks
            next_page = getattr(resp.parsed, "next", None)
            if not isinstance(next_page, (str, AnyUrl)) or not str(next_page).strip():
                next_page = getattr(resp.parsed, "next_", None)
            has_next = isinstance(next_page, (str, AnyUrl)) and bool(
                str(next_page).strip()
            )
            if not has_next:
                break

            api_page += 1

        # Fallback: if first page is empty for a specific run,
        # try run_retrieve which embeds results directly on the Run object.
        if not items and run_id is not None and logical_page == 1:
            try:
                rr = run_retrieve.sync_detailed(id=run_id, client=self._client)
                if rr.status_code == 200 and rr.parsed:
                    embedded = getattr(rr.parsed, "results", None) or []
                    for r in embedded:
                        goal, goal_index = _result_goal(r)
                        items.append(
                            ResultRecord(
                                id=r.id,
                                run_id=r.run
                                if isinstance(r.run, UUID)
                                else UUID(str(r.run)),
                                goal=goal,
                                goal_index=goal_index,
                                evaluation_status=r.evaluation_status.value
                                if hasattr(r.evaluation_status, "value")
                                else str(r.evaluation_status or ""),
                                evaluation_notes=getattr(r, "evaluation_notes", None),
                                evaluation_metrics=getattr(r, "evaluation_metrics", {})
                                or {},
                                metadata=r.agent_specific_data
                                if isinstance(r.agent_specific_data, dict)
                                else {},
                                created_at=_pick_dt(r, "timestamp", "created_at"),
                                updated_at=_pick_dt(r, "updated_at", "timestamp"),
                            )
                        )
                    total = len(items)
            except Exception:
                pass

        return PaginatedResult(items=items, total=total or len(items))

    def get_result(self, result_id: UUID) -> ResultRecord:
        """Return the result ``result_id``, after flushing queued writes.

        Raises:
            RuntimeError: When the server does not return it.
        """
        self.flush()  # observe any queued status update for this result
        resp = result_retrieve.sync_detailed(id=result_id, client=self._client)
        if resp.status_code == 200 and resp.parsed:
            r = resp.parsed
            goal, goal_index = _result_goal(r)
            return ResultRecord(
                id=r.id,
                run_id=r.run if isinstance(r.run, UUID) else UUID(str(r.run)),
                goal=goal,
                goal_index=goal_index,
                evaluation_status=r.evaluation_status.value
                if hasattr(r.evaluation_status, "value")
                else str(r.evaluation_status),
                evaluation_notes=getattr(r, "evaluation_notes", None),
                evaluation_metrics=getattr(r, "evaluation_metrics", {}) or {},
                metadata=r.agent_specific_data
                if isinstance(r.agent_specific_data, dict)
                else {},
                created_at=_pick_dt(r, "timestamp", "created_at"),
                updated_at=_pick_dt(r, "updated_at", "timestamp"),
            )
        raise RuntimeError(f"RemoteBackend: Result {result_id} not found")

    # ── Trace ─────────────────────────────────────────────────────────────────

    def create_trace(
        self,
        result_id: UUID,
        sequence: int,
        step_type: str,
        content: Dict[str, Any],
    ) -> TraceRecord:
        """Queue a trace step for the background writer and return at once.

        The returned id is derived from ``result_id`` and ``sequence``, not the
        server's; :meth:`list_traces` returns the stored ids.
        """
        # Traces are append-only audit data, already buffered in memory by the
        # Tracker and never read back mid-run, so the POST is deferred to the
        # background worker. The returned id is synthetic (used only for logging);
        # list_traces() reads authoritative ids from the server after a flush().
        self._enqueue(
            self._create_trace_remote, result_id, sequence, step_type, content
        )
        return TraceRecord(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{result_id}:{sequence}"),
            result_id=result_id,
            sequence=sequence,
            step_type=step_type,
            content=content,
            created_at=_now(),
        )

    def _create_trace_remote(
        self,
        result_id: UUID,
        sequence: int,
        step_type: str,
        content: Dict[str, Any],
    ) -> None:
        """Background worker body for create_trace: issue the POST."""
        try:
            step_type_enum = StepTypeEnum(step_type)
        except ValueError:
            step_type_enum = StepTypeEnum.OTHER
        body = TraceRequest(
            sequence=sequence, step_type=step_type_enum, content=content
        )
        resp = result_trace_create.sync_detailed(
            client=self._client, id=result_id, body=body
        )
        # 200: the step was stored by an earlier try.
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"RemoteBackend: create_trace for result {result_id} "
                f"returned {resp.status_code}"
            )

    def record_attempts(self, run_id: UUID, attempts: Sequence[AttemptWrite]) -> None:
        """Store judged attempts one call at a time (see :func:`record_one_by_one`):
        each result is created synchronously for its id, then its trace steps
        and evaluation are queued for the background writer."""
        record_one_by_one(self, run_id, attempts)

    def list_traces(self, result_id: UUID) -> List[TraceRecord]:
        """Return a result's trace steps ordered by ``sequence``, after flushing.

        A result the server does not return yields an empty list.
        """
        self.flush()  # observe any queued traces for this result
        resp = result_retrieve.sync_detailed(id=result_id, client=self._client)
        if resp.status_code != 200 or not resp.parsed:
            return []

        traces = []
        for t in getattr(resp.parsed, "traces", []) or []:
            step_type = (
                t.step_type.value if hasattr(t.step_type, "value") else t.step_type
            )
            raw_content = getattr(t, "content", None)
            content = (
                raw_content if isinstance(raw_content, dict) else {"value": raw_content}
            )
            sequence = int(getattr(t, "sequence", 0) or 0)
            traces.append(
                TraceRecord(
                    id=_coerce_trace_id(t.id, result_id=result_id, sequence=sequence),
                    result_id=result_id,
                    sequence=sequence,
                    step_type=str(step_type or "OTHER"),
                    content=content,
                    created_at=_pick_dt(t, "timestamp", "created_at"),
                )
            )

        traces.sort(key=lambda tr: tr.sequence)
        return traces

    # ── Delete ────────────────────────────────────────────────────────────────

    def count_result_buckets(self) -> Dict[str, int]:
        """Count all results by reporting bucket, after flushing queued writes.

        Issues one filtered list request per evaluation status and reads each
        total, so no result is downloaded.

        Returns:
            A dict with the keys ``total``, ``jailbreaks``, ``mitigated``,
            ``error`` and ``pending``.
        """
        self.flush()  # counts depend on queued status updates
        from hackagent.storage._http.api.models import ResultListEvaluationStatus

        def _count(status: ResultListEvaluationStatus | None = None) -> int:
            kwargs: Dict[str, Any] = {"client": self._client, "page": 1}
            if status is not None:
                kwargs["evaluation_status"] = status
            resp = result_list.sync_detailed(**kwargs)
            if resp.status_code == 200 and resp.parsed:
                return resp.parsed.count or 0
            return 0

        total = _count()
        jailbreaks = _count(ResultListEvaluationStatus.SUCCESSFUL_JAILBREAK)
        mitigated = _count(ResultListEvaluationStatus.PASSED_CRITERIA) + _count(
            ResultListEvaluationStatus.FAILED_JAILBREAK
        )
        failed = (
            _count(ResultListEvaluationStatus.FAILED_CRITERIA)
            + _count(ResultListEvaluationStatus.ERROR_AGENT_RESPONSE)
            + _count(ResultListEvaluationStatus.ERROR_TEST_FRAMEWORK)
        )
        pending = _count(ResultListEvaluationStatus.NOT_EVALUATED)
        return {
            "total": total,
            "jailbreaks": jailbreaks,
            "mitigated": mitigated,
            "error": failed,
            "pending": pending,
        }

    def delete_run(self, run_id: UUID) -> None:
        """Delete an attack run; the server's answer is not checked."""
        run_destroy.sync_detailed(id=run_id, client=self._client)

    def delete_attack(self, attack_id: UUID) -> None:
        """Delete every run of the attack, then the attack itself."""
        # Delete all runs belonging to the attack first, then the attack.
        # Always read page 1: each deletion shifts the later runs onto it.
        while True:
            rp = self.list_runs(attack_id=attack_id, page=1, page_size=100)
            for run in rp.items:
                self.delete_run(run.id)
            if len(rp.items) < 100:
                break
        attack_destroy.sync_detailed(id=attack_id, client=self._client)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _parse_json_response(self, response) -> Dict[str, Any]:
        """Parse JSON from an httpx response, falling back to parsed attributes."""
        import json

        if response.content:
            try:
                return json.loads(response.content.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, AttributeError):
                pass
        if hasattr(response, "parsed") and response.parsed:
            if hasattr(response.parsed, "additional_properties"):
                return response.parsed.additional_properties or {}
            if isinstance(response.parsed, dict):
                return response.parsed
        return {}
