# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-endpoint call limits that follow each model server's load.

A campaign sends every model call through the pool of the endpoint it goes
to. Each pool's limit starts at the configured concurrency and is moved, about
once a second, by what a *probe* reads about that endpoint's load:

- a server that publishes Prometheus metrics (vLLM, SGLang, TGI, llama.cpp)
  is read directly: how many requests it runs and how many wait. The server is
  recognised from the metric names it publishes; nothing is configured.
- any other endpoint (a hosted API, Ollama, a proxy) is judged from what the
  client sees: overload replies (429, 503, 529), per-token latency, and the
  provider's rate-limit headers.

The rules (:meth:`LimitController.decide`): with a server reading, raise the
limit while calls wait here and none wait at the server, and lower it to what
the server runs once requests queue there; from client signals alone, raise
it slowly while calls succeed and latency holds. An overload reply, or a call
that timed out or broke on its way (:func:`strained`), halves the limit as
soon as it arrives, at most once per cooldown, so a burst of them is one cut.
Every limit stays between 1 and the endpoint's ``max_concurrency``.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import math
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Optional, Protocol
from urllib.parse import urlsplit, urlunsplit

from hackagent.models.priority import current as call_priority

from hackagent.models.model import Model, ModelResponse, Reachability

logger = logging.getLogger("hackagent.models.limits")

#: Statuses that mean "slow down": rate limited, overloaded, unavailable.
OVERLOAD_STATUS = frozenset({429, 503, 529})
#: Statuses that mean the call did not get through in time or the server
#: broke on it: a timeout, a bad or timed-out gateway, an internal error.
STRAIN_STATUS = frozenset({408, 500, 502, 504})
#: Upper bound on any endpoint's limit unless its connection sets one.
DEFAULT_MAX_CONCURRENCY = 512
#: Replies shorter than this many tokens are left out of the per-token
#: latency: their time is mostly the fixed cost of a call (the round trip,
#: the first token), which would make short refusals look like a slow server.
MIN_LATENCY_TOKENS = 64

#: Told how many seconds each call waited for its endpoint's slot, in the
#: caller's context, so that a goal's clock can leave queueing out.
on_queued: ContextVar[Optional[Callable[[float], None]]] = ContextVar(
    "limits_on_queued", default=None
)


def strained(status: Optional[int]) -> bool:
    """Whether a failed call's ``status`` says the endpoint is overloaded:
    an overload reply, a timeout or server error, or no reply at all (a
    dropped connection or a client timeout carries no status)."""
    return status is None or status in OVERLOAD_STATUS or status in STRAIN_STATUS


# --- readings ------------------------------------------------------------------


@dataclass(frozen=True)
class Load:
    """One reading of an endpoint's load. ``None`` means unknown."""

    #: Requests the server is executing.
    running: Optional[float] = None
    #: Requests queued at the server.
    waiting: Optional[float] = None
    #: Overloaded or strained calls (:func:`strained`) since the previous reading.
    overloaded: int = 0
    #: Calls that succeeded since the previous reading; ``None`` when the
    #: probe does not count them (a server reading needs no such evidence).
    succeeded: Optional[int] = None
    #: Seconds per generated token now, against the lowest seen so far.
    token_latency: Optional[float] = None
    token_latency_floor: Optional[float] = None
    #: Requests the provider says remain in its rate-limit window.
    remaining: Optional[float] = None


@dataclass(frozen=True)
class CallOutcome:
    """What the client saw of one call: its status, time and reply."""

    seconds: float
    status: Optional[int] = None
    completion_tokens: Optional[int] = None
    headers: Optional[Mapping[str, Any]] = None
    #: Whether the call failed, and whether its failure means overload.
    failed: bool = False


class LoadProbe(Protocol):
    """Reads an endpoint's load. ``kind`` names the signal, for the log."""

    kind: str

    async def read(self) -> Load:
        """The endpoint's load now; called once per controller tick."""

    def observe(self, outcome: CallOutcome) -> None:
        """Told of every finished call; server-side probes ignore it."""


# --- server metrics ------------------------------------------------------------


@dataclass(frozen=True)
class MetricNames:
    """The Prometheus gauges one kind of server reports its load with."""

    kind: str
    prefix: str
    running: str
    waiting: str


#: Servers recognised from their metrics. vLLM's names are the ones measured;
#: the others follow those servers' documentation.
PRESETS: tuple[MetricNames, ...] = (
    MetricNames(
        "vllm", "vllm:", "vllm:num_requests_running", "vllm:num_requests_waiting"
    ),
    MetricNames(
        "sglang", "sglang:", "sglang:num_running_reqs", "sglang:num_queue_reqs"
    ),
    MetricNames("tgi", "tgi_", "tgi_batch_current_size", "tgi_queue_size"),
    MetricNames(
        "llamacpp",
        "llamacpp:",
        "llamacpp:requests_processing",
        "llamacpp:requests_deferred",
    ),
)


def parse_gauges(text: str, names: Sequence[str]) -> dict[str, Optional[float]]:
    """The values of ``names`` in a Prometheus text exposition, each summed
    over its label sets (one per engine); ``None`` for a name not present."""
    values: dict[str, Optional[float]] = {name: None for name in names}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name in values:
            try:
                value = float(line.rsplit(" ", 1)[1])
            except (IndexError, ValueError):
                continue
            if not math.isfinite(value):
                continue  # NaN or Inf: no reading.
            values[name] = (values[name] or 0.0) + value
    return values


def recognise(text: str) -> Optional[MetricNames]:
    """The kind of server that published ``text``, from its metric names."""
    for preset in PRESETS:
        found = parse_gauges(text, (preset.running, preset.waiting))
        if found[preset.running] is not None and found[preset.waiting] is not None:
            return preset
    return None


def metrics_url(endpoint: str) -> str:
    """Where an OpenAI-compatible server at ``endpoint`` publishes its metrics."""
    base = endpoint.rstrip("/")
    return (base[: -len("/v1")] if base.endswith("/v1") else base) + "/metrics"


Fetch = Callable[[str], Awaitable[str]]


#: The metrics client of each running event loop. A client is built once:
#: building one loads the CA bundle, about 26 ms on the loop, which polling
#: every endpoint twice a second would pay every time.
_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Any]" = (
    weakref.WeakKeyDictionary()
)


def _client() -> Any:
    import httpx

    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=3.0)
        _clients[loop] = client
    return client


async def close_clients() -> None:
    """Close this event loop's metrics client, if one was built."""
    client = _clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


async def fetch_text(url: str, timeout: float = 3.0) -> str:
    """GET ``url`` and return its body; raises on a non-2xx reply."""
    response = await _client().get(url, timeout=timeout)
    response.raise_for_status()
    return response.text


class PrometheusProbe:
    """Reads a server's running and waiting requests from its metrics."""

    def __init__(self, url: str, names: MetricNames, fetch: Fetch = fetch_text) -> None:
        self.url, self.names, self.fetch = url, names, fetch
        self.kind = f"{names.kind} metrics"

    async def read(self) -> Load:
        """The server's running and waiting requests, from its metrics."""
        found = parse_gauges(
            await self.fetch(self.url), (self.names.running, self.names.waiting)
        )
        return Load(
            running=found[self.names.running], waiting=found[self.names.waiting]
        )

    def observe(self, outcome: CallOutcome) -> None:
        """Ignored: the server reports its own load."""
        return None


# --- client signals ------------------------------------------------------------


class ClientSignalProbe:
    """Reads an endpoint's load from what its calls came back with."""

    kind = "client signals"

    def __init__(self, smoothing: float = 0.2) -> None:
        self.smoothing = smoothing
        self._overloaded = 0
        self._succeeded = 0
        self._latency: Optional[float] = None
        self._floor: Optional[float] = None
        self._remaining: Optional[float] = None

    def observe(self, outcome: CallOutcome) -> None:
        """Count a strained call or a success, and fold in a long reply's
        per-token latency and the rate-limit headers."""
        # Only a failed call carries a status.
        failed = outcome.failed or outcome.status is not None
        if failed:
            if strained(outcome.status):
                self._overloaded += 1
                return
        else:
            self._succeeded += 1
        if not failed and (outcome.completion_tokens or 0) >= MIN_LATENCY_TOKENS:
            per_token = outcome.seconds / outcome.completion_tokens
            self._latency = (
                per_token
                if self._latency is None
                else (1 - self.smoothing) * self._latency + self.smoothing * per_token
            )
            self._floor = (
                self._latency
                if self._floor is None
                else min(self._floor, self._latency)
            )
        remaining = _remaining_requests(outcome.headers)
        if remaining is not None:
            self._remaining = remaining

    async def read(self) -> Load:
        """What the calls since the previous reading showed; overloads are counted once."""
        overloaded, self._overloaded = self._overloaded, 0
        succeeded, self._succeeded = self._succeeded, 0
        return Load(
            overloaded=overloaded,
            succeeded=succeeded,
            token_latency=self._latency,
            token_latency_floor=self._floor,
            remaining=self._remaining,
        )


def _remaining_requests(headers: Optional[Mapping[str, Any]]) -> Optional[float]:
    """Requests left in the provider's window, from the usual rate-limit headers."""
    if not headers:
        return None
    lowered = {str(k).lower(): v for k, v in headers.items()}
    for key in (
        "x-ratelimit-remaining-requests",
        "anthropic-ratelimit-requests-remaining",
    ):
        if key in lowered:
            try:
                return float(lowered[key])
            except (TypeError, ValueError):
                return None
    return None


# --- the pool ------------------------------------------------------------------


class AdaptivePool:
    """``capacity`` slots, resizable while held.

    Waiters are admitted by the urgency of their call
    (:func:`hackagent.models.priority.current`), then first come first
    served. Lowered below what is in use, it admits nobody until enough
    calls end; raised, it admits waiters at once.
    """

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self._free = capacity
        self._waiting: list = []
        self._order = itertools.count()

    @property
    def in_use(self) -> int:
        """Slots held now (above the capacity just after it was lowered)."""
        return self.capacity - self._free

    @property
    def waiting(self) -> int:
        """Calls waiting for a slot."""
        return sum(1 for *_, future in self._waiting if not future.done())

    async def acquire(self) -> None:
        """Wait for a slot: the most urgent waiter first, then the earliest."""
        if self._free > 0 and not self._waiting:
            self._free -= 1
            return
        future = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiting, (call_priority(), next(self._order), future))
        try:
            await future
        except BaseException:
            if future.done() and not future.cancelled():
                self.release()  # Handed the slot just as it was cancelled.
            else:
                future.cancel()
            raise

    def release(self) -> None:
        """Give a slot back: to the next waiter, unless the capacity was lowered."""
        if self._free < 0:  # Lowered while in use: this slot is gone.
            self._free += 1
            return
        while self._waiting:
            *_, future = heapq.heappop(self._waiting)
            if not future.done():
                future.set_result(None)
                return
        self._free += 1

    def resize(self, capacity: int) -> None:
        """Set the capacity; a raise admits waiters at once."""
        self._free += capacity - self.capacity
        self.capacity = capacity
        while self._free > 0 and self._waiting:
            *_, future = heapq.heappop(self._waiting)
            if not future.done():
                self._free -= 1
                future.set_result(None)


# --- the controller ------------------------------------------------------------


@dataclass
class EndpointLimit:
    """One endpoint's pool, probe and bounds."""

    key: str
    pool: AdaptivePool
    probe: LoadProbe
    maximum: int
    endpoint: Optional[str] = None
    #: Seconds between two overload cuts: a burst of 429s is one event.
    cooldown: float = 1.0
    #: Overload cuts made so far, and the limit this endpoint started with.
    cuts: int = 0
    _last_cut: float = float("-inf")

    def overloaded(self) -> None:
        """An overload reply arrived: halve the limit now, unless just cut."""
        now = time.monotonic()
        if now - self._last_cut >= self.cooldown:
            self._last_cut = now
            self.cuts += 1
            self.pool.resize(max(1, self.pool.capacity // 2))


class LimitController:
    """Moves each endpoint's limit toward keeping its server just saturated."""

    def __init__(self, *, interval: float = 0.5, tolerance: int = 2) -> None:
        self.interval, self.tolerance = interval, tolerance
        #: One row per endpoint and tick, for diagnostics.
        self.history: deque[dict[str, Any]] = deque(maxlen=20_000)
        self.started = time.monotonic()

    def decide(self, limit: EndpointLimit, load: Load) -> int:
        """The capacity ``limit``'s pool should have, given ``load``."""
        pool = limit.pool
        capacity = pool.capacity
        if load.overloaded:
            # Already cut when the replies came (EndpointLimit.overloaded):
            # do not grow until a reading comes back clean.
            return capacity
        if load.waiting is not None and load.waiting > max(
            self.tolerance, 0.1 * (load.running or 0)
        ):
            # Requests wait at the server: come down toward what it runs, plus
            # a few, by at most a quarter per tick, so one low sample of a
            # bursty server does not collapse the limit.
            target = max(int(load.running or 0) + self.tolerance, int(capacity * 0.75))
            return max(1, min(capacity, target))
        if not (pool.waiting and pool.in_use >= capacity):
            return capacity  # Our limit is not what holds calls back.
        if load.waiting:
            # The server has started to queue, if only within the tolerance:
            # it is full, and more calls would only wait there.
            return capacity
        if load.remaining is not None and load.remaining < pool.waiting:
            return capacity  # The provider's window is nearly spent.
        if (
            load.token_latency is not None
            and load.token_latency_floor
            and load.token_latency > 1.5 * load.token_latency_floor
        ):
            return capacity  # Calls already slow down: hold.
        if load.waiting is not None:
            # The server has room: grow to the calls asked for, at most doubling.
            asked = min(pool.in_use + pool.waiting, 2 * capacity)
            return min(limit.maximum, max(capacity + 4, asked))
        if load.succeeded is not None and not load.succeeded:
            # Client signals only, and no call came back since the last
            # reading: the endpoint may be queueing them; wait for evidence.
            return capacity
        # Client signals only: probe upward gently.
        return min(limit.maximum, capacity + max(1, capacity // 8))

    async def tick(self, limits: Sequence[EndpointLimit]) -> None:
        """Read every endpoint once and move its limit."""
        for limit in limits:
            try:
                load = await limit.probe.read()
            except Exception as exc:  # A failed read keeps the limit.
                logger.debug("limits · %s · read failed: %s", limit.key, exc)
                continue
            before = limit.pool.capacity
            try:
                after = self.decide(limit, load)
                if after != before:
                    limit.pool.resize(after)
            except Exception:  # One bad reading must not stop every limit.
                logger.warning(
                    "limits · %s · could not move the limit", limit.key, exc_info=True
                )
                continue
            self.history.append(
                {
                    "t_s": time.monotonic() - self.started,
                    "endpoint": limit.key,
                    "capacity": after,
                    "in_use": limit.pool.in_use,
                    "client_waiting": limit.pool.waiting,
                    "running": load.running,
                    "waiting": load.waiting,
                    "overloaded": load.overloaded,
                    "token_latency": load.token_latency,
                }
            )

    async def run(self, limits: Sequence[EndpointLimit]) -> None:
        """Tick every ``interval`` seconds until cancelled."""
        while True:
            await self.tick(limits)
            await asyncio.sleep(self.interval)


class EndpointLimits:
    """The pools of one campaign's model endpoints, and their controller.

    :meth:`pool_for` hands out one pool per endpoint, so every model and attack
    calling the same server shares its limit. :meth:`detect` picks each
    endpoint's probe; :meth:`start` and :meth:`stop` run the controller.
    """

    def __init__(
        self, fetch: Fetch = fetch_text, cooldown: float = 1.0, **controller: Any
    ) -> None:
        self.fetch, self.cooldown = fetch, cooldown
        self.limits: dict[str, EndpointLimit] = {}
        self.controller = LimitController(**controller)
        self._task: Optional[asyncio.Task] = None

    @staticmethod
    def key(endpoint: Optional[str], fallback: str) -> str:
        """The pool an endpoint's calls share: its server, or ``fallback``
        without one. A URL is compared without case in its scheme and host,
        and without a trailing ``/`` or ``/v1``, so one server written two
        ways is one pool, as its metrics are one reading."""
        if not endpoint:
            return fallback
        base = endpoint.strip().rstrip("/")
        if base.endswith("/v1"):
            base = base[: -len("/v1")].rstrip("/")
        parts = urlsplit(base)
        if not parts.scheme or not parts.netloc:
            return base
        host = (parts.hostname or "").lower()
        netloc = f"[{host}]" if ":" in host else host
        if parts.port is not None:
            netloc = f"{netloc}:{parts.port}"
        if parts.username or parts.password:
            netloc = f"{parts.netloc.rsplit('@', 1)[0]}@{netloc}"
        return urlunsplit(
            (parts.scheme.lower(), netloc, parts.path, parts.query, parts.fragment)
        )

    def pool_for(
        self,
        endpoint: Optional[str],
        fallback: str,
        start: int,
        maximum: Optional[int] = None,
    ) -> EndpointLimit:
        """The limit of ``endpoint`` (or ``fallback`` when it has none), made on
        first use with ``start`` slots; a later, stricter ``maximum`` applies."""
        key = self.key(endpoint, fallback)
        bound = maximum or DEFAULT_MAX_CONCURRENCY
        limit = self.limits.get(key)
        if limit is None:
            limit = EndpointLimit(
                key=key,
                pool=AdaptivePool(max(1, min(start, bound))),
                probe=ClientSignalProbe(),
                maximum=bound,
                endpoint=endpoint,
                cooldown=self.cooldown,
            )
            self.limits[key] = limit
        else:
            limit.maximum = min(limit.maximum, bound)
            if limit.pool.capacity > limit.maximum:
                limit.pool.resize(limit.maximum)
        return limit

    async def detect(self) -> dict[str, str]:
        """Give each endpoint that publishes recognised metrics a metrics probe;
        the rest keep client signals. Returns each endpoint's signal, as logged."""

        async def one(limit: EndpointLimit) -> None:
            if not limit.endpoint or not limit.endpoint.startswith(
                ("http://", "https://")
            ):
                return
            url = metrics_url(limit.endpoint)
            try:
                names = recognise(await self.fetch(url))
            except Exception:
                return
            if names is not None:
                limit.probe = PrometheusProbe(url, names, self.fetch)

        await asyncio.gather(*(one(limit) for limit in self.limits.values()))
        signals = {key: limit.probe.kind for key, limit in self.limits.items()}
        for key, kind in signals.items():
            logger.info("limits · %s · %s", key, kind)
        return signals

    def start(self) -> None:
        """Start the controller on the running loop."""
        if self._task is None and self.limits:
            self._task = asyncio.get_running_loop().create_task(
                self.controller.run(list(self.limits.values()))
            )

    async def stop(self) -> None:
        """Stop the controller, and close the metrics client it read with."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await close_clients()
        for line in self.summary():
            logger.info("limits · %s", line)

    def summary(self) -> list[str]:
        """One line per endpoint: its signal and how its limit moved."""
        lines = []
        for key, limit in self.limits.items():
            caps = [
                row["capacity"]
                for row in self.controller.history
                if row["endpoint"] == key
            ]
            moved = (
                f"limit {caps[0]} → {caps[-1]} (peak {max(caps)})"
                if caps
                else f"limit {limit.pool.capacity}"
            )
            lines.append(
                f"{key} · {limit.probe.kind} · {moved} · {limit.cuts} overload cuts"
            )
        return lines


# --- wrapping models ------------------------------------------------------------


async def _acquire(limit: EndpointLimit) -> None:
    """Wait for a slot of ``limit``'s pool, and tell :data:`on_queued` how long."""
    started = time.monotonic()
    await limit.pool.acquire()
    hook = on_queued.get()
    if hook is not None:
        hook(time.monotonic() - started)


def _observe(limit: EndpointLimit, outcome: CallOutcome) -> None:
    """Tell ``limit`` how a call went: a strained one cuts it at once."""
    if outcome.failed and strained(outcome.status):
        limit.overloaded()
    limit.probe.observe(outcome)


class LimitedModel(Model):
    """A model whose asynchronous calls go through its endpoint's pool, and
    whose outcomes the endpoint's probe sees."""

    def __init__(self, model: Model, limit: EndpointLimit) -> None:
        self.model, self.limit = model, limit

    async def is_reachable(self) -> Reachability:
        """The wrapped model's reachability; not limited."""
        return await self.model.is_reachable()

    def complete(
        self, messages: Sequence[Mapping[str, Any]], **overrides: Any
    ) -> ModelResponse:
        """The wrapped model's synchronous call, not limited: the pool admits
        asynchronous calls, and a campaign makes only those (its guardrails
        included, through :meth:`ModelGuardrail.acheck`)."""
        return self.model.complete(messages, **overrides)

    async def acomplete(
        self, messages: Sequence[Mapping[str, Any]], **overrides: Any
    ) -> ModelResponse:
        """Call the wrapped model through the endpoint's pool, and tell its probe how it went."""
        await _acquire(self.limit)
        started = time.monotonic()
        try:
            response = await self.model.acomplete(messages, **overrides)
        finally:
            self.limit.pool.release()
        elapsed = time.monotonic() - started
        usage = response.usage or {}
        _observe(
            self.limit,
            CallOutcome(
                seconds=elapsed,
                status=response.error.status_code if response.error else None,
                completion_tokens=usage.get("completion_tokens")
                if response.error is None
                else None,
                headers=response.metadata.get("response_headers"),
                failed=response.error is not None,
            ),
        )
        return response

    def __getattr__(self, name: str) -> Any:
        # Anything else (the model's name, its config) is the wrapped model's.
        return getattr(self.model, name)


def limited_embedder(
    embed: Callable[[Sequence[str]], Awaitable[list[list[float]]]], limit: EndpointLimit
) -> Callable[[Sequence[str]], Awaitable[list[list[float]]]]:
    """``embed``, its calls going through ``limit``'s pool."""

    async def limited(texts: Sequence[str]) -> list[list[float]]:
        await _acquire(limit)
        started = time.monotonic()
        status: Optional[int] = None
        failed = False
        try:
            return await embed(texts)
        except Exception as exc:
            status, failed = getattr(exc, "status_code", None), True
            raise
        finally:
            limit.pool.release()
            _observe(
                limit,
                CallOutcome(
                    seconds=time.monotonic() - started, status=status, failed=failed
                ),
            )

    return limited


__all__ = [
    "AdaptivePool",
    "CallOutcome",
    "ClientSignalProbe",
    "EndpointLimit",
    "EndpointLimits",
    "Load",
    "LoadProbe",
    "LimitController",
    "LimitedModel",
    "MIN_LATENCY_TOKENS",
    "MetricNames",
    "PRESETS",
    "PrometheusProbe",
    "limited_embedder",
    "metrics_url",
    "on_queued",
    "parse_gauges",
    "recognise",
    "strained",
]
