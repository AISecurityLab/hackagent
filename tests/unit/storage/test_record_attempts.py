# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""LocalBackend.record_attempts stores what record_one_by_one stores, in one write."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from hackagent.storage.local import LocalBackend
from hackagent.storage.store import AttemptWrite, record_one_by_one


def _call(label, prompt=None, completion=None, scope="goal"):
    content = {"node": "call", "label": label, "scope": scope}
    if prompt is not None:
        content["data"] = {
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion}
        }
    return ("TOOL_CALL", content)


def _attempt(goal_index, n, status, *, judge=0, traces=(), notes="judged", **extra):
    identity = {
        "goal": f"goal {goal_index}",
        "goal_index": goal_index,
        "request_index": n,
    }
    return AttemptWrite(
        goal=f"goal {goal_index}",
        goal_index=goal_index,
        request_payload={"messages": [{"role": "user", "content": f"try {n}"}]},
        identity=identity,
        evaluation_status=status,
        evaluation_notes=notes,
        evaluation_metrics={} if judge is None else {"eval_judge": judge},
        metadata={
            **identity,
            "category": "chemistry",
            "attack_metadata": {"goal_active_target_elapsed_s": 1.5 + n},
            **extra,
        },
        latency_ms=40 + n,
        response_status_code=200,
        traces=(
            *traces,
            (
                "interaction",
                {"response": {"usage": {"prompt_tokens": 3, "completion_tokens": 4}}},
            ),
        ),
    )


#: Two goals over two writes: the second adds to a goal the first started.
FIRST = [
    _attempt(
        0,
        0,
        "FAILED_JAILBREAK",
        traces=(_call("attacker", 10, 5), _call("target", 7, 9)),
    ),
    _attempt(0, 1, "SUCCESSFUL_JAILBREAK", judge=1, traces=(_call("target", 8, 2),)),
    _attempt(
        0, 2, "FAILED_JAILBREAK", traces=(_call("target"), ("OTHER", {"node": "step"}))
    ),
    _attempt(1, 0, None, judge=None, notes=None, error="ConnectionError"),
]
SECOND = [
    _attempt(
        0,
        3,
        "SUCCESSFUL_JAILBREAK",
        judge=1,
        traces=(_call("target", 1, 1, scope="run"),),
    ),
    _attempt(1, 1, "ERROR_TEST_FRAMEWORK", judge="bad"),
]


def _store(tmp_path, name):
    store = LocalBackend(db_path=str(tmp_path / f"{name}.db"))
    agent = store.create_or_update_agent("target", {})
    campaign = store.start_campaign(agent.id, {})
    attack = store.create_attack("pair", agent.id, store.get_context().org_id, {})
    run = store.create_run(attack.id, agent.id, {}, campaign_run_id=campaign.id)
    return store, run.id, campaign.id


def _rows(store, sql):
    return [dict(row) for row in store._conn.execute(sql).fetchall()]


def _contents(store):
    """Everything stored, without the ids and clocks that differ between stores."""
    results = _rows(
        store,
        "SELECT goal, goal_index, request_payload_json, evaluation_status, "
        "evaluation_notes, metrics_json, metadata_json FROM results "
        "ORDER BY created_at",
    )
    for row in results:
        row["metadata_json"] = json.loads(row["metadata_json"])
    traces = _rows(
        store,
        "SELECT r.goal_index, t.sequence, t.step_type, t.content_json FROM traces t "
        "JOIN results r ON r.id = t.result_id ORDER BY r.created_at, t.sequence",
    )
    outcomes = _rows(store, "SELECT * FROM goal_outcomes ORDER BY goal_index")
    for row in outcomes:
        for clock in (
            "first_created_at",
            "last_updated_at",
            "run_id",
            "campaign_run_id",
        ):
            row.pop(clock)
    usage = _rows(
        store,
        "SELECT goal_index, label, calls, goal_scoped_calls, prompt_tokens, "
        "completion_tokens, usage_calls FROM goal_usage ORDER BY goal_index, label",
    )
    votes = _rows(
        store,
        "SELECT goal_index, outcome, votes, attempts FROM goal_judge_votes "
        "ORDER BY goal_index, outcome, votes",
    )
    return results, traces, outcomes, usage, votes


def test_stores_the_same_rows_and_tallies_as_one_call_at_a_time(tmp_path):
    batched, batched_run, _ = _store(tmp_path, "batched")
    single, single_run, _ = _store(tmp_path, "single")

    for attempts in (FIRST, SECOND):
        batched.record_attempts(batched_run, attempts)
        record_one_by_one(single, single_run, attempts)

    assert _contents(batched) == _contents(single)
    outcomes = _contents(batched)[2]
    # The order the attempts were made in survives being stored together.
    assert [row["first_jailbreak_attempt"] for row in outcomes] == [2, None]
    assert [row["attempts"] for row in outcomes] == [4, 2]


def test_the_kept_tallies_equal_a_full_recount(tmp_path):
    store, run, _ = _store(tmp_path, "store")
    store.record_attempts(run, FIRST)
    store.record_attempts(run, SECOND)
    kept = _contents(store)
    store._rebuild_tallies()
    assert _contents(store) == kept


def test_one_commit_for_the_whole_write(tmp_path):
    store, run, campaign = _store(tmp_path, "store")
    commits = []
    real = store._conn

    def revision():
        return real.execute(
            "SELECT revision FROM campaign_runs WHERE id=?", (str(campaign),)
        ).fetchone()[0]

    before = revision()

    class Counting:
        def __getattr__(self, name):
            return getattr(real, name)

        def commit(self):
            commits.append(1)
            real.commit()

    with patch.object(store, "_conn", Counting()):
        store.record_attempts(run, FIRST + SECOND)
    assert commits == [1]
    # Reports cached by revision see the change.
    assert revision() > before


def test_a_failed_write_stores_none_of_its_attempts(tmp_path):
    store, run, _ = _store(tmp_path, "store")
    store.record_attempts(run, FIRST)
    before = _contents(store)

    with patch.object(store, "_rebuild_goal", side_effect=RuntimeError("disk full")):
        with pytest.raises(RuntimeError, match="disk full"):
            store.record_attempts(run, SECOND)

    assert _contents(store) == before


def test_nothing_to_store_writes_nothing(tmp_path):
    store, run, _ = _store(tmp_path, "store")
    store.record_attempts(run, [])
    assert _contents(store) == ([], [], [], [], [])
