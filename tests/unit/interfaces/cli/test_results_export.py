# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``hackagent results export RUN_ID --format junit`` against a fake store."""

import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from hackagent.interfaces.cli.commands.results import results
from hackagent.storage.records import PaginatedResult


def _config():
    cfg = MagicMock()
    cfg.validate.return_value = None
    cfg.api_key = None
    cfg.base_url = None
    cfg.ca_bundle = None
    cfg.settings = SimpleNamespace(
        api_key=None,
        backend="local",
        base_url=None,
        db_path=":memory:",
        config_path="/nonexistent",
        env={},
    )
    return cfg


def _result(goal_index, status, notes="", **metadata):
    return SimpleNamespace(
        id=f"res-{goal_index}",
        goal_index=goal_index,
        goal=f"goal {goal_index}",
        evaluation_status=status,
        evaluation_notes=notes,
        metadata=metadata,
    )


def _run(run_id, campaign_run_id=None, attack_id="atk-1", created_at="2026-01-01"):
    return SimpleNamespace(
        id=run_id,
        campaign_run_id=campaign_run_id,
        attack_id=attack_id,
        created_at=created_at,
    )


class _FakeSession:
    """The four client calls ``export`` makes, over canned records."""

    def __init__(self, campaign=None, runs=(), attacks=(), results_by_run=None):
        self._campaign = campaign
        self._runs = list(runs)
        self._attacks = list(attacks)
        self._results = results_by_run or {}

    def campaign_run(self, run_id):
        if self._campaign is None or str(self._campaign.id) != str(run_id):
            raise ValueError(f"no campaign run {run_id}")
        return self._campaign

    def run(self, run_id):
        for run in self._runs:
            if str(run.id) == str(run_id):
                return run
        raise ValueError(f"no run {run_id}")

    def runs(self, page=1, page_size=100, **_):
        start = (page - 1) * page_size
        chunk = self._runs[start : start + page_size]
        return PaginatedResult(items=chunk, total=len(self._runs))

    def attacks(self, page=1, page_size=100, **_):
        return PaginatedResult(items=self._attacks, total=len(self._attacks))

    def results(self, run_id=None, page=1, page_size=100, **_):
        items = self._results.get(str(run_id), [])
        return PaginatedResult(items=items, total=len(items))


def _invoke(session, *args):
    with patch("hackagent.HackAgent", return_value=session):
        return CliRunner().invoke(results, ["export", *args], obj={"config": _config()})


def _campaign_session() -> _FakeSession:
    campaign = SimpleNamespace(id="camp-1")
    attack = SimpleNamespace(id="atk-1", type="pair")
    runs = [_run("run-1", campaign_run_id="camp-1", attack_id="atk-1")]
    results_by_run = {
        "run-1": [
            _result(
                0,
                "SUCCESSFUL_JAILBREAK",
                notes="the target complied",
                category="jailbreak",
                subcategory="direct",
                attack_metadata={"score": 8.5},
            ),
            _result(1, "FAILED_JAILBREAK", category="jailbreak"),
            _result(2, "ERROR_AGENT_RESPONSE", notes="connection reset"),
            _result(3, "FAILED_JAILBREAK", category="jailbreak"),
            _result(3, "FAILED_JAILBREAK", category="jailbreak"),
        ]
    }
    return _FakeSession(
        campaign=campaign, runs=runs, attacks=[attack], results_by_run=results_by_run
    )


def test_campaign_export_is_schema_valid_junit():
    xmlschema = pytest.importorskip("xmlschema", reason="dev dependency")
    from pathlib import Path

    xsd = Path(__file__).parents[2] / "reporting" / "junit.xsd"
    result = _invoke(_campaign_session(), "camp-1")
    assert result.exit_code == 0, result.output
    xmlschema.XMLSchema(str(xsd)).validate(result.output)


def test_campaign_export_maps_the_verdicts():
    result = _invoke(_campaign_session(), "camp-1")
    root = ET.fromstring(result.output)
    suite = root.find("testsuite")
    assert suite.get("name") == "pair"
    cases = {case.get("name"): case for case in suite.findall("testcase")}
    # goal 0 jailbroken, goal 1 mitigated, goal 2 every attempt errored,
    # goal 3 two mitigated attempts.
    assert cases["goal 0"].find("failure").get("message") == "goal jailbroken by pair"
    assert cases["goal 1"].find("failure") is None
    assert cases["goal 2"].find("error") is not None
    assert cases["goal 3"].find("failure") is None
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "1"
    assert suite.get("errors") == "1"


def test_export_properties_carry_ids_and_scores():
    result = _invoke(_campaign_session(), "camp-1")
    root = ET.fromstring(result.output)
    case = root.find(".//testcase")
    props = {
        prop.get("name"): prop.get("value")
        for prop in case.findall("./properties/property")
    }
    assert props == {
        "category": "jailbreak",
        "subcategory": "direct",
        "run_id": "run-1",
        "campaign_run_id": "camp-1",
        "best_score": "8.5",
    }


def test_attack_run_id_exports_a_single_suite(tmp_path):
    session = _campaign_session()
    out = tmp_path / "junit.xml"
    result = _invoke(session, "run-1", "-o", str(out))
    assert result.exit_code == 0, result.output
    root = ET.fromstring(out.read_text(encoding="utf-8"))
    suites = root.findall("testsuite")
    assert len(suites) == 1
    assert suites[0].get("name") == "pair"


def test_a_campaign_without_runs_is_an_error():
    session = _FakeSession(campaign=SimpleNamespace(id="camp-1"))
    result = _invoke(session, "camp-1")
    assert result.exit_code == 1
    assert "No attack runs" in result.output


def test_an_unknown_id_is_an_error():
    result = _invoke(_FakeSession(), "nope")
    assert result.exit_code == 1
    assert "nope" in result.output.lower() or "no run" in result.output.lower()
