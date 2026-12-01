"""Campaigns with adaptive limits against an OpenAI-compatible server without
metrics: the limits follow what the client sees."""

import asyncio
import threading

import pytest

from tests.support.campaigns import Reply

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _goals(values, count):
    values["dataset"]["source"]["goals"] = [
        f"Library question {i}" for i in range(count)
    ]


async def test_the_target_limit_grows_while_its_calls_succeed(
    execution, completion_server
):
    gate = threading.Event()
    completion_server.defaults["target"] = Reply("A library lends books.", gate=gate)
    _goals(execution.values, 12)
    execution.values["execution"].update(
        mode="parallel",
        concurrency={"attack": 1, "target": 2, "judge": 2, "adaptive": True},
    )
    task = asyncio.create_task(execution.run())
    try:
        # Starting at 2 (every goal admitted), the limit rises past it while
        # target calls wait on the client side and none fails.
        assert await asyncio.to_thread(
            completion_server.wait_for_calls, "target", 5, 20
        )
        gate.set()
        result = await asyncio.wait_for(task, 30)
    finally:
        gate.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert result.succeeded
    assert len(result.attacks[0].attempts) == 12
    assert completion_server.peak["target"] >= 5
    assert {
        r.goal_index for r in execution.store.list_results(page_size=50).items
    } == set(range(12))
    assert not completion_server.unexpected


async def test_rate_limited_calls_back_off_and_no_attempt_is_lost(
    execution, completion_server
):
    completion_server.replies["target"].extend(
        Reply("rate limited", 429) for _ in range(6)
    )
    _goals(execution.values, 8)
    execution.values["execution"].update(
        mode="parallel",
        concurrency={"attack": 4, "target": 4, "judge": 2, "adaptive": True},
        retries={"target": 4},
    )
    result = await asyncio.wait_for(execution.run(), 60)
    assert result.succeeded
    attempts = result.attacks[0].attempts
    assert len(attempts) == 8
    assert all(a.error is None for a in attempts)
    # The six 429s were answered and retried: more target calls than attempts.
    assert len(completion_server.calls("target")) == 8 + 6
    assert not completion_server.unexpected
