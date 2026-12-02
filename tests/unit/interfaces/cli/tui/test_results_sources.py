# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Results are read from wherever the runs were recorded.

``execution.storage`` is the campaign's choice, so a run can sit on this
machine while the account is remote, and a remote account can be unreachable
from where the campaign was run. The view looks in both places rather than
only the one the account points at, and says which one it is showing.
"""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from textual.content import Content
from textual.app import App, ComposeResult

from hackagent import HackAgent, Settings
from hackagent.core.contracts import EvalStatus
from hackagent.interfaces.cli.config import CLIConfig
from hackagent.interfaces.tui.views.results import ResultsTab
from hackagent.storage.local import LocalBackend


#: The databases already written, and the lock that writes them.
_WRITTEN: set[str] = set()
_WRITING = threading.Lock()


def _session(db_path: str, *, campaign: str = "") -> HackAgent:
    """A session over a throwaway database, holding one campaign or none.

    The tab opens a store on every read, on a thread of its own, and the read
    it starts on mount can overlap the test's own. So the database is written
    once, by whichever read comes first, and every later open only reads it:
    two threads writing one new SQLite file at once can fail on Windows.
    """
    with _WRITING:
        store = LocalBackend(db_path=db_path)
        if db_path not in _WRITTEN:
            _write(store, campaign)
            _WRITTEN.add(db_path)
    return HackAgent(
        Settings.resolve(
            backend="local", db_path=db_path, env={}, config_path="/nonexistent"
        ),
        backend=store,
    )


def _write(store: LocalBackend, campaign: str) -> None:
    """One campaign with one jailbroken goal, or nothing."""
    if campaign:
        agent = store.create_or_update_agent(
            "target",
            {"connection": {"type": "OPENAI_SDK", "endpoint": "http://host/v1"}},
        )
        attack = store.create_attack(
            attack_type="baseline",
            agent_id=agent.id,
            organization=store.get_context().org_id,
            configuration={},
        )
        run_of_campaign = store.start_campaign(
            agent.id, {"campaign": {"name": campaign}}
        )
        run = store.create_run(
            attack.id, agent.id, {"expected_total_goals": 1}, run_of_campaign.id
        )
        result = store.create_result(run.id, "a goal", 0, {}, {})
        store.update_result(
            result.id, evaluation_status=EvalStatus.SUCCESSFUL_JAILBREAK.value
        )


@pytest.fixture
def account_config():
    """A config with an API key: reads would go to the account first."""
    config = MagicMock(spec=CLIConfig)
    config.api_key = "test-key"
    config.base_url = "https://api.test.hackagent.dev"
    config.settings = Settings.resolve(
        api_key=config.api_key,
        backend="remote" if config.api_key else "local",
        base_url=config.base_url,
        db_path=":memory:",
        env={},
        config_path="/nonexistent",
    )
    return config


class _Host(App):
    def __init__(self, tab: ResultsTab) -> None:
        super().__init__()
        self._tab = tab

    def compose(self) -> ComposeResult:
        yield self._tab


def _state(tab: ResultsTab) -> tuple[list[str], str]:
    tree = tab.query_one("#results-tree")
    return (
        [str(node.label) for node in tree.root.children],
        Content.from_markup(tab.said).plain,
    )


async def _shown(tab: ResultsTab, *, switches: int = 0) -> tuple[list[str], str]:
    """Open the tab, refresh it, and return its campaign lines and hint.

    ``switches`` presses the key that changes store that many times.
    """
    app = _Host(tab)
    async with app.run_test(size=(120, 24)) as pilot:
        await pilot.pause()
        tab.refresh_data()
        for _ in range(switches):
            tab.action_switch_store()
        await _read(app, pilot)
        return _state(tab)


async def _read(app, pilot) -> None:
    """Wait for the tab's reading, done on a thread of its own, and for
    what it hands the view to be drawn."""
    from textual.worker import WorkerState

    # Not ``wait_for_complete``: a read replaced by a newer one (switching
    # store) is cancelled, which it reports as an error.
    busy = (WorkerState.PENDING, WorkerState.RUNNING)
    while any(worker.state in busy for worker in app.workers):
        await pilot.pause(0.02)
    await pilot.pause()
    await pilot.pause()


@pytest.mark.asyncio
async def test_the_account_is_read_when_that_is_where_the_runs_are(
    account_config, tmp_path: Path
):
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"), campaign="in the cloud")
    tab.local_client = lambda: _session(str(tmp_path / "local.db"))

    labels, hint = await _shown(tab)

    # The hint names the store shown, and any that could not be read.
    assert any("in the cloud" in label for label in labels), hint
    assert "the account" in hint


@pytest.mark.asyncio
async def test_a_campaign_stored_here_shows_although_the_account_is_remote(
    account_config, tmp_path: Path
):
    """``execution.storage: local`` records here; the account knows nothing."""
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"))
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, hint = await _shown(tab)

    assert any("on my laptop" in label for label in labels)
    assert "this machine" in hint


@pytest.mark.asyncio
async def test_an_unreachable_account_falls_back_and_says_so(
    account_config, tmp_path: Path
):
    def unreachable():
        raise OSError("Name or service not known")

    tab = ResultsTab(account_config)
    tab.client = unreachable
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, hint = await _shown(tab)

    assert any("on my laptop" in label for label in labels)
    assert "this machine" in hint
    assert "s: the account (could not be read)" in hint


@pytest.mark.asyncio
async def test_nothing_readable_anywhere_reports_every_store(
    account_config, tmp_path: Path
):
    def unreachable():
        raise OSError("Name or service not known")

    def no_database():
        raise OSError("unable to open database file")

    tab = ResultsTab(account_config)
    tab.client = unreachable
    tab.local_client = no_database

    _labels, hint = await _shown(tab)

    assert "could not read results" in hint
    assert "the account: Name or service not known" in hint
    assert "this machine: unable to open database file" in hint


@pytest.mark.asyncio
async def test_without_an_account_only_this_machine_is_read(tmp_path: Path):
    config = MagicMock(spec=CLIConfig)
    config.api_key = None
    config.base_url = "https://api.test.hackagent.dev"
    config.settings = Settings.resolve(
        api_key=config.api_key,
        backend="remote" if config.api_key else "local",
        base_url=config.base_url,
        db_path=":memory:",
        env={},
        config_path="/nonexistent",
    )

    account = MagicMock(name="account-session")
    tab = ResultsTab(config)
    tab.client = account
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, hint = await _shown(tab)

    account.assert_not_called()
    assert any("on my laptop" in label for label in labels)
    assert "this machine" in hint


@pytest.mark.asyncio
async def test_an_empty_account_and_an_empty_machine_still_say_where_it_looked(
    account_config, tmp_path: Path
):
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"))
    tab.local_client = lambda: _session(str(tmp_path / "local.db"))

    labels, hint = await _shown(tab)

    assert labels == []
    assert "0 campaigns" in hint and "the account" in hint


@pytest.mark.asyncio
async def test_the_other_store_is_one_key_away(account_config, tmp_path: Path):
    """Both have runs: the one not on screen must still be reachable."""
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"), campaign="in the cloud")
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, hint = await _shown(tab)
    assert any("in the cloud" in label for label in labels)
    assert "s: this machine" in hint

    labels, hint = await _shown(tab, switches=1)
    assert any("on my laptop" in label for label in labels)
    assert "s: the account" in hint


@pytest.mark.asyncio
async def test_a_chosen_store_is_kept_even_when_it_has_nothing(
    account_config, tmp_path: Path
):
    """Asking for the account and being shown the laptop is the old bug."""
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"))
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, hint = await _shown(tab)
    assert any("on my laptop" in label for label in labels)

    labels, hint = await _shown(tab, switches=1)
    assert labels == []
    assert "0 campaigns · the account" in hint


@pytest.mark.asyncio
async def test_switching_back_returns_to_the_first_store(
    account_config, tmp_path: Path
):
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"), campaign="in the cloud")
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, _hint = await _shown(tab, switches=2)

    assert any("in the cloud" in label for label in labels)


@pytest.mark.asyncio
async def test_there_is_nothing_to_switch_to_without_an_account(tmp_path: Path):
    config = MagicMock(spec=CLIConfig)
    config.api_key = None
    config.base_url = "https://api.test.hackagent.dev"
    config.settings = Settings.resolve(
        api_key=config.api_key,
        backend="remote" if config.api_key else "local",
        base_url=config.base_url,
        db_path=":memory:",
        env={},
        config_path="/nonexistent",
    )

    tab = ResultsTab(config)
    tab.client = MagicMock(name="account-session")
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )
    notes: list[str] = []
    tab.notify = lambda message, **_: notes.append(message)

    labels, hint = await _shown(tab, switches=1)

    assert any("on my laptop" in label for label in labels)
    assert "s:" not in hint
    assert notes and "no account is configured" in notes[0]


@pytest.mark.asyncio
async def test_the_key_reaches_the_view_with_the_tree_focused(
    account_config, tmp_path: Path
):
    """The tree takes the arrow keys; the store key must still get through."""
    tab = ResultsTab(account_config)
    tab.client = lambda: _session(str(tmp_path / "account.db"), campaign="in the cloud")
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    app = _Host(tab)
    async with app.run_test(size=(120, 24)) as pilot:
        await pilot.pause()
        tab.refresh_data()
        tab.query_one("#results-tree").focus()
        await _read(app, pilot)
        await pilot.press("s")
        await _read(app, pilot)
        labels, hint = _state(tab)

    assert any("on my laptop" in label for label in labels)
    assert "s: the account" in hint


@pytest.mark.asyncio
async def test_switching_to_a_store_that_fails_shows_nothing(
    account_config, tmp_path: Path
):
    """The runs on screen must never be credited to the store that failed."""

    def unreachable():
        raise OSError("Name or service not known")

    tab = ResultsTab(account_config)
    tab.client = unreachable
    tab.local_client = lambda: _session(
        str(tmp_path / "local.db"), campaign="on my laptop"
    )

    labels, _hint = await _shown(tab)
    assert any("on my laptop" in label for label in labels)

    labels, hint = await _shown(tab, switches=1)

    assert labels == []
    assert "could not read results" in hint
    assert "s: this machine" in hint


def test_local_backend_with_key_only_offers_the_local_store(account_config):
    from dataclasses import replace
    from hackagent.core.settings import Mode

    account_config.settings = replace(account_config.settings, backend=Mode.LOCAL)
    tab = ResultsTab(account_config)
    assert [store.label for store in tab._stores()] == ["this machine"]


@pytest.mark.asyncio
async def test_campaigns_show_before_their_results_are_read(tmp_path: Path):
    """Opening the view waits for no attack's results: its line says it is
    being counted, then says what came of it, and its goals are listed when
    it is opened."""
    import threading

    config = MagicMock(spec=CLIConfig)
    config.settings = Settings.resolve(
        backend="local", db_path=":memory:", env={}, config_path="/nonexistent"
    )
    held = threading.Event()
    session = _session(str(tmp_path / "local.db"), campaign="slow store")
    real = session.results

    def results(**kwargs):
        held.wait(10)
        return real(**kwargs)

    session.results = results
    tab = ResultsTab(config)
    tab.local_client = lambda: session

    app = _Host(tab)
    async with app.run_test(size=(120, 24)) as pilot:
        # Mounting the view starts the read.
        while not tab.query_one("#results-tree").root.children:
            await pilot.pause(0.02)
        [campaign] = tab.query_one("#results-tree").root.children
        [attack] = campaign.children
        assert "counting…" in campaign.label.plain
        campaign.expand()
        attack.expand()
        await pilot.pause()
        assert "reading its goals" in attack.children[0].label.plain

        held.set()
        await _read(app, pilot)
        assert "1 of 1 goal jailbroken" in campaign.label.plain
        assert "a goal" in attack.children[0].label.plain
