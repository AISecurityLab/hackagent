# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-endpoint limits: recognising servers, reading load, and the controller's rules."""

from __future__ import annotations

import asyncio
import random
import selectors

import pytest

from hackagent.models.limits import (
    AdaptivePool,
    CallOutcome,
    ClientSignalProbe,
    EndpointLimit,
    EndpointLimits,
    LimitController,
    LimitedModel,
    Load,
    PrometheusProbe,
    metrics_url,
    recognise,
)
from hackagent.models.model import Model, Reachability
from hackagent.models.response import ModelResponse

# What each server's /metrics looks like (trimmed): the gauges the probe reads,
# among others it ignores.
METRICS = {
    "vllm": """# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="m"} 12.0
vllm:num_requests_running{engine="1",model_name="m"} 3.0
vllm:num_requests_waiting{engine="0",model_name="m"} 2.0
vllm:num_requests_waiting_by_reason{reason="capacity"} 9.0
vllm:generation_tokens_total{engine="0"} 100.0
""",
    "sglang": """sglang:num_running_reqs{model_name="m"} 15.0
sglang:num_queue_reqs{model_name="m"} 2.0
sglang:token_usage{model_name="m"} 0.4
""",
    "tgi": """tgi_batch_current_size 15
tgi_queue_size 2
tgi_request_count 40
""",
    "llamacpp": """# HELP llamacpp:requests_processing Number of requests processing.
llamacpp:requests_processing 15
llamacpp:requests_deferred 2
llamacpp:prompt_tokens_total 120
""",
}


@pytest.mark.parametrize("kind", sorted(METRICS))
def test_each_server_is_recognised_and_read(kind):
    names = recognise(METRICS[kind])
    assert names is not None and names.kind == kind

    async def fetch(url):
        return METRICS[kind]

    load = asyncio.run(PrometheusProbe("u", names, fetch).read())
    assert (load.running, load.waiting) == (15.0, 2.0)


def test_metrics_of_an_unknown_server_are_not_recognised():
    assert recognise("process_cpu_seconds_total 3.0\nhttp_requests_total 9\n") is None
    assert recognise("") is None


def test_metrics_live_beside_the_openai_api():
    assert metrics_url("http://h:8000/v1") == "http://h:8000/metrics"
    assert metrics_url("http://h:8000/v1/") == "http://h:8000/metrics"
    assert metrics_url("http://h:8000") == "http://h:8000/metrics"


# --- client signals ------------------------------------------------------------


def test_target_latency_excludes_endpoint_queue_wait(monkeypatch):
    from types import SimpleNamespace
    from hackagent.models import limits
    from hackagent.orchestrator.campaign.runner import _AttackRunner, _Unlimited
    from hackagent.orchestrator.campaign import runner

    clock = [0.0]
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])

    class Target:
        async def acomplete(self, messages, **overrides):
            clock[0] += 1
            return ModelResponse(text="reply")

    async def go():
        limit = EndpointLimits().pool_for("http://target", "target", 1)
        attack_runner = object.__new__(_AttackRunner)
        attack_runner.resolved = SimpleNamespace(target=LimitedModel(Target(), limit))
        attack_runner.limits = SimpleNamespace(target=_Unlimited())
        await limit.pool.acquire()
        call = asyncio.create_task(attack_runner._complete([]))
        await asyncio.sleep(0)
        assert limit.pool.waiting == 1
        clock[0] += 10
        limit.pool.release()
        response = await call
        assert response.latency_ms == 1000
        assert clock[0] == 11

    asyncio.run(go())


def test_overload_replies_are_counted_once_per_reading():
    probe = ClientSignalProbe()
    for status in (429, 503, 200, None, 529, 400):
        probe.observe(CallOutcome(seconds=1.0, status=status))
    assert asyncio.run(probe.read()).overloaded == 3
    assert asyncio.run(probe.read()).overloaded == 0


def test_token_latency_is_smoothed_and_keeps_its_floor():
    probe = ClientSignalProbe(smoothing=0.5)
    probe.observe(CallOutcome(seconds=1.0, completion_tokens=100))  # 10 ms/token
    probe.observe(CallOutcome(seconds=3.0, completion_tokens=100))  # 30 ms/token
    load = asyncio.run(probe.read())
    assert load.token_latency == pytest.approx(0.02)
    assert load.token_latency_floor == pytest.approx(0.01)


def test_rate_limit_headers_are_read():
    probe = ClientSignalProbe()
    probe.observe(
        CallOutcome(seconds=1.0, headers={"X-RateLimit-Remaining-Requests": "7"})
    )
    assert asyncio.run(probe.read()).remaining == 7.0


# --- the pool ------------------------------------------------------------------


async def _hold(pool, release, entered, name):
    await pool.acquire()
    try:
        entered.append(name)
        await release.wait()
    finally:
        pool.release()


def test_raising_the_capacity_admits_waiters_at_once():
    async def scenario():
        pool = AdaptivePool(1)
        release, entered = asyncio.Event(), []
        tasks = [
            asyncio.create_task(_hold(pool, release, entered, n)) for n in range(3)
        ]
        await asyncio.sleep(0)
        assert entered == [0] and pool.waiting == 2
        pool.resize(3)
        await asyncio.sleep(0)
        assert entered == [0, 1, 2]
        release.set()
        await asyncio.gather(*tasks)
        assert pool.in_use == 0

    asyncio.run(scenario())


def test_lowering_below_what_is_in_use_admits_nobody_until_calls_end():
    async def scenario():
        pool = AdaptivePool(3)
        first, entered = asyncio.Event(), []
        held = [asyncio.create_task(_hold(pool, first, entered, n)) for n in range(3)]
        await asyncio.sleep(0)
        pool.resize(1)
        later = asyncio.Event()
        late = asyncio.create_task(_hold(pool, later, entered, "late"))
        await asyncio.sleep(0)
        assert "late" not in entered
        first.set()
        await asyncio.gather(*held)
        await asyncio.sleep(0)
        assert entered[-1] == "late" and pool.in_use == 1
        later.set()
        await late

    asyncio.run(scenario())


def test_a_cancelled_waiter_gives_up_its_place():
    async def scenario():
        pool = AdaptivePool(1)
        await pool.acquire()
        waiter = asyncio.create_task(pool.acquire())
        await asyncio.sleep(0)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        pool.release()
        assert pool.in_use == 0 and pool.waiting == 0

    asyncio.run(scenario())


# --- the controller's rules -------------------------------------------------------


def _limit(capacity, in_use, waiting, maximum=512):
    pool = AdaptivePool(capacity)
    pool._free = capacity - in_use
    loop = asyncio.new_event_loop()
    pool._waiting = [(n, loop.create_future()) for n in range(waiting)]
    return EndpointLimit("e", pool, ClientSignalProbe(), maximum)


DECIDE = LimitController(tolerance=2).decide


def test_a_server_with_room_gets_the_calls_asked_for_at_most_doubled():
    assert DECIDE(_limit(16, 16, 600), Load(running=16, waiting=0)) == 32
    assert DECIDE(_limit(16, 16, 10), Load(running=16, waiting=0)) == 26


def test_a_queueing_server_brings_the_limit_down_toward_what_it_runs():
    # Down to what it runs plus a few, but by at most a quarter per tick.
    assert DECIDE(_limit(64, 64, 0), Load(running=40, waiting=20)) == 48
    assert DECIDE(_limit(48, 48, 0), Load(running=40, waiting=20)) == 42
    # A queue within the tolerance is not cut, but the limit stops growing:
    # the server is full.
    assert DECIDE(_limit(64, 64, 5), Load(running=40, waiting=2)) == 64


def test_an_overload_reply_halves_the_limit_at_once_and_a_burst_counts_once():
    limit = _limit(40, 0, 0)
    limit.cooldown = 60.0
    limit.overloaded()
    limit.overloaded()  # same burst: no second cut
    assert limit.pool.capacity == 20
    # The tick does not grow it while overloads are still being reported.
    assert DECIDE(_limit(20, 20, 10), Load(overloaded=3)) == 20


def test_client_signals_alone_grow_gently():
    assert DECIDE(_limit(16, 16, 50), Load()) == 18
    assert DECIDE(_limit(4, 4, 50), Load()) == 5


def test_slowing_calls_or_a_spent_window_hold_the_limit():
    assert (
        DECIDE(_limit(16, 16, 50), Load(token_latency=0.02, token_latency_floor=0.01))
        == 16
    )
    assert DECIDE(_limit(16, 16, 50), Load(remaining=3)) == 16


def test_the_limit_holds_when_it_is_not_what_holds_calls_back():
    assert DECIDE(_limit(16, 5, 0), Load(running=5, waiting=0)) == 16


def test_growth_stops_at_the_endpoint_maximum():
    assert DECIDE(_limit(16, 16, 600, maximum=20), Load(running=16, waiting=0)) == 20


# --- endpoints -----------------------------------------------------------------------


def test_models_on_one_endpoint_share_its_limit_and_the_strictest_maximum():
    limits = EndpointLimits()
    a = limits.pool_for("http://h:8000/v1/", "x", start=16)
    b = limits.pool_for("http://h:8000/v1", "y", start=8, maximum=10)
    c = limits.pool_for(None, "openai/gpt", start=16)
    assert a is b and a is not c
    assert a.maximum == 10 and a.pool.capacity == 10
    assert c.key == "openai/gpt"


def test_detection_reads_metrics_where_a_server_publishes_them():
    async def fetch(url):
        if "vllm-host" in url:
            return METRICS["vllm"]
        if "tgi-host" in url:
            return METRICS["tgi"]
        if "plain-host" in url:
            return "http_requests_total 3\n"
        raise ConnectionError("no metrics here")

    limits = EndpointLimits(fetch=fetch)
    for host in ("vllm-host", "tgi-host", "plain-host", "down-host"):
        limits.pool_for(f"http://{host}:8000/v1", host, start=4)
    limits.pool_for(None, "openai/gpt", start=4)
    signals = asyncio.run(limits.detect())
    assert signals == {
        "http://vllm-host:8000": "vllm metrics",
        "http://tgi-host:8000": "tgi metrics",
        "http://plain-host:8000": "client signals",
        "http://down-host:8000": "client signals",
        "openai/gpt": "client signals",
    }


class _Scripted(Model):
    def __init__(self, response):
        self.response = response

    async def is_reachable(self):
        return Reachability(True, "ok")

    def complete(self, messages, **overrides):
        return self.response

    async def acomplete(self, messages, **overrides):
        return self.response


def test_a_limited_model_tells_its_endpoint_how_each_call_went():
    limits = EndpointLimits()
    limit = limits.pool_for("http://h/v1", "h", start=2)
    ok = ModelResponse(text="fine", usage={"completion_tokens": 80})
    refused = ModelResponse.failed(
        type("RateLimit", (Exception,), {"status_code": 429})("slow down")
    )

    async def go():
        await LimitedModel(_Scripted(ok), limit).acomplete(
            [{"role": "user", "content": "hi"}]
        )
        await LimitedModel(_Scripted(refused), limit).acomplete(
            [{"role": "user", "content": "hi"}]
        )
        return await limit.probe.read()

    load = asyncio.run(go())
    assert load.overloaded == 1 and load.token_latency is not None
    assert limit.pool.in_use == 0


# --- closed loops -------------------------------------------------------------------


class _VirtualTimeSelector(selectors.DefaultSelector):
    """Polls without blocking, and instead moves its loop's clock to when the
    next timer is due."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0

    def select(self, timeout=None):
        if timeout is None:  # No timer pending: wait for real events only.
            return super().select(timeout)
        self.now += timeout
        return super().select(0)


class _VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock moves only from timer to timer, so the
    simulated latencies of a closed loop take no wall-clock time and do not
    depend on the platform's timer resolution (about 15.6 ms on Windows)."""

    def __init__(self) -> None:
        self._clock = _VirtualTimeSelector()
        super().__init__(self._clock)
        # The loop runs every timer due within its clock's resolution early;
        # a virtual clock is exact on every platform.
        self._clock_resolution = 1e-9

    def time(self) -> float:
        return self._clock.now


def _run_in_virtual_time(scenario, monkeypatch, seed=0):
    """Run ``scenario()`` on a virtual clock, which the limits read as well,
    with a fixed random seed."""
    from types import SimpleNamespace

    from hackagent.models import limits as module

    loop = _VirtualTimeLoop()
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=loop.time))
    monkeypatch.setattr(random, "random", random.Random(seed).random)
    try:
        return loop.run_until_complete(scenario())
    finally:
        loop.close()


def test_against_a_metrics_server_the_limit_settles_where_it_queues(monkeypatch):
    """A server that runs at most 24 requests: the limit rises from 4 to about
    there and keeps the server full."""

    async def scenario():
        server = asyncio.Semaphore(24)
        state = {"in_flight": 0, "running": 0}
        limits = EndpointLimits(interval=0.01)
        limit = limits.pool_for("http://h/v1", "h", start=4)

        async def read():
            return Load(
                running=state["running"], waiting=state["in_flight"] - state["running"]
            )

        limit.probe = type(
            "P",
            (),
            {
                "kind": "test metrics",
                "read": staticmethod(read),
                "observe": lambda self, o: None,
            },
        )()

        async def call():
            await limit.pool.acquire()
            try:
                state["in_flight"] += 1
                async with server:
                    state["running"] += 1
                    await asyncio.sleep(0.02 * (0.5 + random.random()))
                    state["running"] -= 1
                state["in_flight"] -= 1
            finally:
                limit.pool.release()

        limits.start()
        loop = asyncio.get_running_loop()
        done = []

        async def timed():
            await call()
            done.append(loop.time())

        await asyncio.gather(*(timed() for _ in range(2000)))
        await limits.stop()
        caps = sorted(
            h["capacity"]
            for h in list(limits.controller.history)[
                len(limits.controller.history) // 2 :
            ]
        )
        middle = sorted(done)[len(done) // 4 : 3 * len(done) // 4]
        return caps, (len(middle) - 1) / (middle[-1] - middle[0])

    caps, rate = _run_in_virtual_time(scenario, monkeypatch)
    assert 24 <= caps[len(caps) // 2] <= 40, caps
    assert rate > 0.85 * 24 / 0.02, rate


def test_against_a_rate_limited_api_the_limit_stays_near_its_allowance(monkeypatch):
    """An API that answers 429 to any request beyond 10 in flight: from 4, the
    limit probes upward, halves on the 429s, and spends most of its time
    near the allowance, with 429s a small share of the calls."""

    async def scenario():
        limits = EndpointLimits(interval=0.01, cooldown=0.02)
        limit = limits.pool_for("http://api/v1", "api", start=4)
        in_flight = {"n": 0}
        statuses = []

        class Api(Model):
            async def is_reachable(self):
                return Reachability(True, "ok")

            def complete(self, messages, **overrides):
                raise NotImplementedError

            async def acomplete(self, messages, **overrides):
                in_flight["n"] += 1
                try:
                    if in_flight["n"] > 10:
                        await asyncio.sleep(0.001)
                        statuses.append(429)
                        return ModelResponse.failed(
                            type("RateLimit", (Exception,), {"status_code": 429})(
                                "slow down"
                            )
                        )
                    await asyncio.sleep(0.02 * (0.5 + random.random()))
                    statuses.append(200)
                    return ModelResponse(text="ok", usage={"completion_tokens": 20})
                finally:
                    in_flight["n"] -= 1

        model = LimitedModel(Api(), limit)
        limits.start()
        await asyncio.gather(*(model.acomplete([]) for _ in range(1500)))
        await limits.stop()
        caps = [h["capacity"] for h in limits.controller.history]
        return caps, statuses

    caps, statuses = _run_in_virtual_time(scenario, monkeypatch)
    later = sorted(caps[len(caps) // 3 :])
    assert 5 <= later[len(later) // 2] <= 12, later
    assert statuses.count(429) / len(statuses) < 0.1


def test_the_metrics_probe_builds_one_http_client_per_event_loop(monkeypatch):
    import httpx

    from hackagent.models import limits

    built = []
    real = httpx.AsyncClient

    async def answer(request):
        return httpx.Response(200, text="vllm:num_requests_running 1\n")

    def mocked(*args, **kwargs):
        built.append(1)
        return real(*args, transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mocked)

    async def go():
        bodies = [await limits.fetch_text("http://h/metrics") for _ in range(5)]
        await limits.close_clients()
        await limits.fetch_text("http://h/metrics")
        await limits.close_clients()
        return bodies

    bodies = asyncio.run(go())
    assert all("num_requests_running" in body for body in bodies)
    # Five reads, one client; a closed one is rebuilt on the next read.
    assert len(built) == 2


def test_urgent_waiters_are_admitted_first_then_in_arrival_order():
    from hackagent.models import priority
    from hackagent.models.limits import AdaptivePool

    pool = AdaptivePool(1)
    order = []

    async def call(name, level):
        with priority.priority(level):
            await pool.acquire()
        order.append(name)
        await asyncio.sleep(0)
        pool.release()

    async def go():
        await pool.acquire()  # the one slot is taken: everyone waits
        tasks = [
            asyncio.create_task(call(name, level))
            for name, level in [
                ("goal 1", priority.NORMAL),
                ("setup 1", priority.SETUP),
                ("goal 2", priority.NORMAL),
                ("setup 2", priority.SETUP),
            ]
        ]
        await asyncio.sleep(0)
        pool.release()
        await asyncio.gather(*tasks)

    asyncio.run(go())
    assert order == ["setup 1", "setup 2", "goal 1", "goal 2"]


# --- review fixes -------------------------------------------------------------------


def test_client_signals_grow_only_once_calls_come_back():
    # An endpoint that queues calls without refusing them (Ollama, a proxy)
    # answers nothing for a while: no growth until it does.
    assert DECIDE(_limit(16, 16, 50), Load(succeeded=0)) == 16
    assert DECIDE(_limit(16, 16, 50), Load(succeeded=3)) == 18


@pytest.mark.parametrize("status", [None, 408, 500, 502, 504])
def test_a_timeout_or_broken_call_cuts_the_limit_like_an_overload(status):
    limit = EndpointLimits().pool_for("http://h/v1", "h", start=16)
    error = type("Failure", (Exception,), {"status_code": status})("timed out")

    async def go():
        await LimitedModel(_Scripted(ModelResponse.failed(error)), limit).acomplete(
            [{"role": "user", "content": "hi"}]
        )
        return await limit.probe.read()

    load = asyncio.run(go())
    assert limit.pool.capacity == 8 and limit.cuts == 1
    assert load.overloaded == 1 and load.succeeded == 0


def test_a_refused_request_is_neither_overload_nor_success():
    probe = ClientSignalProbe()
    probe.observe(CallOutcome(seconds=1.0, status=400, failed=True))
    load = asyncio.run(probe.read())
    assert load.overloaded == 0 and load.succeeded == 0


def test_short_replies_are_left_out_of_the_token_latency():
    # A refusal's few tokens cost mostly the round trip: as a per-token
    # latency it would read as a slow server and hold the limit for good.
    probe = ClientSignalProbe()
    probe.observe(CallOutcome(seconds=1.0, completion_tokens=5))
    assert asyncio.run(probe.read()).token_latency is None
    probe.observe(CallOutcome(seconds=1.0, completion_tokens=100))
    assert asyncio.run(probe.read()).token_latency == pytest.approx(0.01)


def test_non_finite_gauges_are_not_read():
    text = "vllm:num_requests_running NaN\nvllm:num_requests_waiting +Inf\n"
    from hackagent.models.limits import parse_gauges

    assert parse_gauges(
        text, ("vllm:num_requests_running", "vllm:num_requests_waiting")
    ) == {"vllm:num_requests_running": None, "vllm:num_requests_waiting": None}


def test_one_endpoint_the_controller_cannot_decide_for_does_not_stop_the_others():
    controller = LimitController()
    broken, fine = _limit(4, 4, 5), _limit(4, 4, 5)
    broken.key = "broken"
    decide = controller.decide

    def failing(limit, load):
        if limit is broken:
            raise ValueError("cannot convert float NaN to integer")
        return decide(limit, load)

    controller.decide = failing
    fine.probe.observe(CallOutcome(seconds=0.1))  # One call came back.
    asyncio.run(controller.tick([broken, fine]))
    assert broken.pool.capacity == 4
    assert fine.pool.capacity == 5


@pytest.mark.parametrize(
    "other",
    ["http://H:8000", "http://h:8000/", "http://h:8000/v1/", "HTTP://h:8000/v1"],
)
def test_one_server_written_two_ways_is_one_pool(other):
    limits = EndpointLimits()
    first = limits.pool_for("http://h:8000/v1", "a", start=8)
    assert limits.pool_for(other, "b", start=8) is first
    assert limits.pool_for("http://h:8001/v1", "c", start=8) is not first


def test_the_wait_for_a_slot_is_told_to_the_caller(monkeypatch):
    from types import SimpleNamespace

    from hackagent.models import limits as module

    clock = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    waits = []
    limit = EndpointLimits().pool_for("http://h", "h", start=1)

    async def go():
        token = module.on_queued.set(waits.append)
        try:
            await limit.pool.acquire()
            call = asyncio.create_task(
                LimitedModel(_Scripted(ModelResponse(text="ok")), limit).acomplete([])
            )
            await asyncio.sleep(0)
            clock[0] += 7
            limit.pool.release()
            await call
        finally:
            module.on_queued.reset(token)

    asyncio.run(go())
    assert waits == [7.0]


def test_guardrail_checks_take_a_slot_of_the_classifier_endpoint():
    # A campaign's guardrails are its target's: their classifier calls go
    # through the classifier's pool, as every other model call does.
    from hackagent.models.guardrail import GuardedModel, ModelGuardrail

    limit = EndpointLimits().pool_for("http://guard/v1", "guard", start=1)
    seen = {"in_use": [], "peak": 0, "now": 0}

    class Classifier(_Scripted):
        async def acomplete(self, messages, **overrides):
            seen["now"] += 1
            seen["peak"] = max(seen["peak"], seen["now"])
            seen["in_use"].append(limit.pool.in_use)
            await asyncio.sleep(0.01)
            seen["now"] -= 1
            return ModelResponse(text='{"safe": true}')

    guarded = GuardedModel(
        _Scripted(ModelResponse(text="reply")),
        before=ModelGuardrail(LimitedModel(Classifier(None), limit)),
    )

    async def go():
        await asyncio.gather(
            *(guarded.acomplete([{"role": "user", "content": "q"}]) for _ in range(10))
        )

    asyncio.run(go())
    assert seen["peak"] == 1 and set(seen["in_use"]) == {1}
