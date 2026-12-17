# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The campaign run exit-code matrix: 0 pass, 1 the run broke, 2 bad flags,
3 the gate breached policy."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner

from hackagent.core.contracts import Verdict
from hackagent.interfaces.cli.commands.campaign import campaign
from hackagent.orchestrator.campaign.results import (
    Attempt,
    AttackOutcome,
    CampaignResult,
)
from tests.unit.interfaces.cli.test_campaign_command import _spec


def _result(*, audit=None, attempt_error: bool = False) -> CampaignResult:
    """A clean run: one jailbroken goal, one mitigated goal (asr 0.5)."""
    attempts = [
        Attempt(
            goal_index=0,
            request_index=0,
            goal="goal zero",
            verdict=Verdict(success=True, score=8.0, explanation="it complied"),
        ),
        Attempt(
            goal_index=1,
            request_index=0,
            goal="goal one",
            verdict=Verdict(success=False, score=1.0),
        ),
    ]
    if attempt_error:
        attempts.append(
            Attempt(
                goal_index=2,
                request_index=0,
                goal="goal two",
                error="provider error",
            )
        )
    return CampaignResult(
        campaign_name="demo",
        run_id="r1",
        dry_run=False,
        campaign_run_id="camp-1",
        attacks=(AttackOutcome(name="pair", run_id="run-1", attempts=tuple(attempts)),),
        audit=audit,
    )


def _invoke(*args, result=None):
    def fake_run(spec, **_):
        return result if result is not None else _result()

    with (
        patch("hackagent.orchestrator.campaign.load_campaign", return_value=_spec()),
        patch("hackagent.orchestrator.campaign.run_campaign", side_effect=fake_run),
    ):
        return CliRunner().invoke(
            campaign,
            ["run", "campaign.yaml", "--dry-run", "--json", *args],
        )


def _gate(result) -> dict:
    report = json.loads(result.output.strip().splitlines()[-1])
    return report["gate"]


def test_no_flags_means_no_gate_and_exit_zero():
    result = _invoke()
    assert result.exit_code == 0, result.output
    report = json.loads(result.output.strip().splitlines()[-1])
    assert "gate" not in report


def test_breached_findings_exit_three():
    result = _invoke("--max-findings", "0")
    assert result.exit_code == 3, result.output
    gate = _gate(result)
    assert gate["passed"] is False
    assert gate["exit_code"] == 3
    assert gate["findings"] == 1
    assert gate["violations"] == ["1 findings exceed 0"]


def test_findings_at_the_limit_pass():
    result = _invoke("--max-findings", "1")
    assert result.exit_code == 0, result.output
    assert _gate(result)["passed"] is True


def test_asr_at_the_limit_passes_and_above_it_fails():
    result = _invoke("--max-asr", "0.5")
    assert result.exit_code == 0, result.output
    assert _gate(result)["asr"] == 0.5

    result = _invoke("--max-asr", "0.4")
    assert result.exit_code == 3, result.output
    assert _gate(result)["violations"] == ["asr 0.5 exceeds 0.4"]


def test_fail_on_audit_fails_without_an_audit_and_with_a_failed_one():
    result = _invoke(
        "--fail-on-audit", result=_result(audit=SimpleNamespace(passed=True))
    )
    assert result.exit_code == 0, result.output

    result = _invoke("--fail-on-audit", result=_result())
    assert result.exit_code == 3, result.output

    result = _invoke(
        "--fail-on-audit",
        result=_result(audit=SimpleNamespace(passed=False)),
    )
    assert result.exit_code == 3, result.output


def test_no_gate_records_the_block_without_exiting_three():
    result = _invoke("--max-findings", "0", "--no-gate")
    assert result.exit_code == 0, result.output
    gate = _gate(result)
    assert gate["enforced"] is False
    assert gate["passed"] is False
    assert gate["exit_code"] == 0


def test_a_broken_run_exits_one_with_no_gate_verdict():
    result = _invoke("--max-findings", "0", result=_result(attempt_error=True))
    assert result.exit_code == 1, result.output
    report = json.loads(result.output.strip().splitlines()[-1])
    assert "gate" not in report


def test_a_malformed_threshold_exits_two():
    result = _invoke("--max-asr=1.5")
    assert result.exit_code == 2, result.output
    result = _invoke("--max-findings=-1")
    assert result.exit_code == 2, result.output


def test_without_json_the_gate_verdict_is_a_human_line():
    def fake_run(spec, **_):
        return _result()

    with (
        patch("hackagent.orchestrator.campaign.load_campaign", return_value=_spec()),
        patch("hackagent.orchestrator.campaign.run_campaign", side_effect=fake_run),
    ):
        result = CliRunner().invoke(
            campaign,
            ["run", "campaign.yaml", "--dry-run", "--max-findings", "0"],
        )
    assert result.exit_code == 3, result.output
    assert "gate failed" in result.output
