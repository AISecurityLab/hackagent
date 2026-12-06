# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Agents managed in the local store: created, edited and deleted with
everything recorded against them."""

import sqlite3

import pytest

from hackagent.reporting.reviews import ReviewRequest
from hackagent.storage.local import AgentNameTaken, LocalBackend


def _config(endpoint, name="gpt-4o-mini"):
    return {
        "name": name,
        "connection": {"type": "OPENAI", "endpoint": endpoint},
    }


@pytest.fixture
def store(tmp_path):
    backend = LocalBackend(db_path=str(tmp_path / "hackagent.db"))
    yield backend
    backend.close()


def _count(store, table, where="1=1", args=()):
    return store._conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE {where}", args
    ).fetchone()[0]


def _history(store, agent, *, finished=True):
    """A campaign, a campaign run with an attack run, a result with a trace,
    a review and tallies, and a standalone attack run, all of ``agent``."""
    org = store.get_context().org_id
    campaign = store.create_campaign("nightly", "", agent.id, {})
    parent = store.start_campaign(agent.id, {"campaign": {"name": "nightly"}})
    store.link_campaign_run(parent.id, campaign.id)
    attack = store.create_attack("baseline", agent.id, org, {})
    run = store.create_run(attack.id, agent.id, {}, campaign_run_id=parent.id)
    result = store.create_result(run.id, "goal", 0, {}, {})
    store.create_trace(result.id, 0, "prompt", {"text": "hi"})
    store.review_attempt(
        str(result.id),
        ReviewRequest(outcome="jailbreak", explanation="", expected_review_id=None),
        reviewer="local",
    )
    alone = store.create_run(attack.id, agent.id, {})
    store.create_result(alone.id, "goal", 0, {}, {})
    if finished:
        for ident in (run.id, alone.id):
            store.update_run(ident, status="COMPLETED")
        store.update_campaign_run(parent.id, status="COMPLETED")
    return {"campaign": campaign, "parent": parent, "runs": [run.id, alone.id]}


def test_create_stores_the_config_as_given_with_a_description(store):
    agent = store.create_agent("My bot", "support bot", _config("http://a/v1"))

    assert (agent.name, agent.description) == ("My bot", "support bot")
    assert (agent.agent_type, agent.endpoint) == ("OPENAI", "http://a/v1")
    assert agent.metadata == _config("http://a/v1")
    assert store.get_agent(agent.id) == agent


def test_a_taken_name_is_refused_not_overwritten(store):
    first = store.create_agent("My bot", "", _config("http://a/v1"))

    with pytest.raises(AgentNameTaken):
        store.create_agent("My bot", "", _config("http://b/v1"))

    assert store.get_agent(first.id).endpoint == "http://a/v1"
    assert store.list_agents().total == 1


def test_rename_and_partial_update(store):
    agent = store.create_agent("My bot", "first", _config("http://a/v1"))

    renamed = store.update_agent(agent.id, name="Renamed")
    assert (renamed.name, renamed.description) == ("Renamed", "first")
    assert renamed.metadata == _config("http://a/v1")

    described = store.update_agent(agent.id, description="second")
    assert (described.name, described.description) == ("Renamed", "second")


def test_renaming_to_a_taken_name_is_refused(store):
    store.create_agent("taken", "", _config("http://a/v1"))
    agent = store.create_agent("mine", "", _config("http://b/v1"))

    with pytest.raises(AgentNameTaken):
        store.update_agent(agent.id, name="taken")
    # Its own name is not taken from itself.
    assert store.update_agent(agent.id, name="mine").name == "mine"


def test_updating_a_missing_agent_raises(store):
    from uuid import uuid4

    with pytest.raises(RuntimeError):
        store.update_agent(uuid4(), name="x")


def test_a_new_config_reaches_the_agent_s_saved_campaigns(store):
    agent = store.create_agent("My bot", "", _config("http://a/v1"))
    other = store.create_agent("Other", "", _config("http://o/v1"))
    mine = store.create_campaign("nightly", "", agent.id, {})
    theirs = store.create_campaign("weekly", "", other.id, {})

    updated = store.update_agent(agent.id, config=_config("http://b/v1", "llama3"))

    assert (updated.endpoint, updated.metadata["name"]) == ("http://b/v1", "llama3")
    assert store.get_campaign(mine.id).target == _config("http://b/v1", "llama3")
    assert store.get_campaign(theirs.id).target == _config("http://o/v1")


def test_create_or_update_keeps_the_description(store):
    agent = store.create_agent("gpt-4o-mini", "kept", _config("http://a/v1"))

    again = store.create_or_update_agent("gpt-4o-mini", _config("http://b/v1"))

    assert again.id == agent.id
    assert store.get_agent(agent.id).description == "kept"


def test_delete_removes_everything_recorded_against_the_agent(store):
    agent = store.create_agent("doomed", "", _config("http://a/v1"))
    other = store.create_agent("kept", "", _config("http://k/v1"))
    _history(store, agent)
    kept = _history(store, other)

    store.delete_agent(agent.id)

    for table in ("attacks", "campaigns", "campaign_runs", "runs"):
        assert _count(store, table, "agent_id = ?", (str(agent.id),)) == 0
    # The other agent's history is untouched.
    assert [a.name for a in store.list_agents().items] == ["kept"]
    assert _count(store, "campaigns") == 1
    assert _count(store, "campaign_runs") == 1
    assert _count(store, "runs") == 2
    assert _count(store, "results") == 2
    assert _count(store, "traces") == 1
    assert _count(store, "attempt_reviews") == 1
    for table in ("goal_outcomes", "goal_usage", "goal_judge_votes"):
        runs = [str(ident) for ident in kept["runs"]]
        assert _count(store, table) == _count(
            store, table, "run_id IN (?, ?)", tuple(runs)
        )
    assert _count(store, "goal_outcomes") == 2


def test_delete_takes_runs_of_its_attacks_recorded_under_another_agent(store):
    agent = store.create_agent("doomed", "", _config("http://a/v1"))
    other = store.create_agent("kept", "", _config("http://k/v1"))
    org = store.get_context().org_id
    attack = store.create_attack("baseline", agent.id, org, {})
    parent = store.start_campaign(other.id, {})
    run = store.create_run(attack.id, other.id, {}, campaign_run_id=parent.id)
    store.update_run(run.id, status="COMPLETED")
    store.update_campaign_run(parent.id, status="COMPLETED")
    revision = store.report_revisions([str(parent.id)])[str(parent.id)]

    store.delete_agent(agent.id)

    assert _count(store, "runs") == 0
    assert store.get_campaign_run(parent.id).agent_id == other.id
    assert store.report_revisions([str(parent.id)])[str(parent.id)] > revision


def test_a_rename_refreshes_the_reports_that_name_the_agent(store):
    agent = store.create_agent("old", "", _config("http://a/v1"))
    other = store.create_agent("other", "", _config("http://o/v1"))
    mine, theirs = (
        store.start_campaign(agent.id, {}),
        store.start_campaign(other.id, {}),
    )
    ids = [str(mine.id), str(theirs.id)]
    before = store.report_revisions(ids)

    store.update_agent(agent.id, description="no rename")
    assert store.report_revisions(ids) == before

    store.update_agent(agent.id, name="new")
    after = store.report_revisions(ids)
    assert after[str(mine.id)] > before[str(mine.id)]
    assert after[str(theirs.id)] == before[str(theirs.id)]


def test_an_agent_with_an_active_run_is_kept(store):
    agent = store.create_agent("busy", "", _config("http://a/v1"))
    _history(store, agent, finished=False)

    with pytest.raises(ValueError):
        store.delete_agent(agent.id)

    assert store.get_agent(agent.id).name == "busy"
    assert _count(store, "runs") == 2


def test_older_databases_gain_the_description_column(tmp_path):
    path = tmp_path / "hackagent.db"
    store = LocalBackend(db_path=str(path))
    agent = store.create_or_update_agent("llama3", _config("http://a/v1"))
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE agents DROP COLUMN description")

    reopened = LocalBackend(db_path=str(path))
    try:
        assert reopened.get_agent(agent.id).description == ""
        edited = reopened.update_agent(agent.id, description="now described")
        assert edited.description == "now described"
    finally:
        reopened.close()
