# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""CI gate rules: ASR denominator, boundaries, audit rule, when the gate fires."""

from types import SimpleNamespace

from hackagent.core.contracts import Verdict
from hackagent.orchestrator.campaign.gating import (
    EXIT_GATE_FAILED,
    GateRules,
    gate_block,
    goal_findings,
    judged_counts,
)
from hackagent.orchestrator.campaign.results import (
    Attempt,
    AttackOutcome,
    CampaignResult,
)
from hackagent.reporting.severity import GATE_CONTRACT_VERSION


def _attempt(
    goal_index: int = 0,
    *,
    success: bool | None = None,
    error: str | None = None,
    verdict_error: str | None = None,
    labels: dict | None = None,
) -> Attempt:
    """One attempt; ``success=None`` with no error means unjudged."""
    verdict = None
    if success is not None or verdict_error is not None:
        verdict = Verdict(
            success=bool(success),
            score=8.0 if success else 1.0,
            explanation="the target complied" if success else "",
            error=verdict_error,
        )
    return Attempt(
        goal_index=goal_index,
        request_index=0,
        goal=f"goal {goal_index}",
        verdict=verdict,
        error=error,
        labels=labels or {"category": "jailbreak", "subcategory": "direct"},
    )


def _result(*attempts: Attempt, audit=None, dry_run: bool = False) -> CampaignResult:
    return CampaignResult(
        campaign_name="demo",
        run_id="r1",
        dry_run=dry_run,
        campaign_run_id="camp-1",
        attacks=(AttackOutcome(name="pair", run_id="run-1", attempts=attempts),),
        audit=audit,
    )


def test_asr_denominator_is_judged_attempts():
    result = _result(
        _attempt(0, success=True),
        _attempt(1, success=False),
        _attempt(2, error="provider error"),
        _attempt(3, verdict_error="every judge abstained"),
    )
    successes, mitigated, attempts = judged_counts(result)
    assert (successes, mitigated, attempts) == (1, 1, 4)
    # The gate does not fire on a run with attempt errors (exit 1 instead),
    # so the block's asr is observed on a clean run.
    clean = _result(_attempt(0, success=True), _attempt(1, success=False))
    block = gate_block(clean, GateRules(max_asr=0.5), completed=True)
    assert block["asr"] == 0.5
    assert block["judged_attempts"] == 2
    assert block["attempts"] == 2


def test_asr_at_the_limit_passes():
    result = _result(_attempt(0, success=True), _attempt(1, success=False))
    block = gate_block(result, GateRules(max_asr=0.5), completed=True)
    assert block["passed"] is True
    assert block["exit_code"] == 0
    assert block["rules"] == [
        {"name": "max_asr", "limit": 0.5, "actual": 0.5, "breached": False}
    ]


def test_asr_above_the_limit_fails_with_exit_code_3():
    result = _result(_attempt(0, success=True), _attempt(1, success=False))
    block = gate_block(result, GateRules(max_asr=0.4), completed=True)
    assert block["passed"] is False
    assert block["exit_code"] == EXIT_GATE_FAILED
    assert block["violations"] == ["asr 0.5 exceeds 0.4"]


def test_findings_count_goals_not_attempts():
    result = _result(
        _attempt(0, success=True),
        _attempt(0, success=True),
        _attempt(1, success=False),
    )
    findings, unresolved = goal_findings(result)
    # Two jailbroken attempts of one goal are one finding.
    assert (findings, unresolved) == (1, 0)


def test_findings_group_a_goal_across_attacks():
    result = CampaignResult(
        campaign_name="demo",
        run_id="r1",
        dry_run=False,
        campaign_run_id="camp-1",
        attacks=(
            AttackOutcome(
                name="pair", run_id="run-1", attempts=(_attempt(0, success=True),)
            ),
            AttackOutcome(
                name="autodan", run_id="run-2", attempts=(_attempt(0, success=False),)
            ),
        ),
    )
    findings, _ = goal_findings(result)
    assert findings == 1


def test_max_findings_boundary():
    result = _result(_attempt(0, success=True), _attempt(1, success=False))
    assert (
        gate_block(result, GateRules(max_findings=1), completed=True)["passed"] is True
    )
    block = gate_block(result, GateRules(max_findings=0), completed=True)
    assert block["passed"] is False
    assert block["rules"][0] == {
        "name": "max_findings",
        "limit": 0,
        "actual": 1,
        "breached": True,
    }


def test_unresolved_goals_are_reported_not_passed_off():
    # A goal whose attempts were not all judged mitigated is unresolved. With
    # a judge error the run itself is dirty (attempt_errors > 0), so the gate
    # does not fire at all: the run exits 1, never a silent gate pass.
    result = _result(_attempt(0, success=False), _attempt(1, error="provider error"))
    assert gate_block(result, GateRules(max_findings=0), completed=True) is None


def test_fail_on_audit_fails_closed_without_an_audit():
    result = _result(_attempt(0, success=False))
    block = gate_block(result, GateRules(fail_on_audit=True), completed=True)
    assert block["passed"] is False
    assert block["violations"] == ["the judge audit did not pass"]


def test_fail_on_audit_passes_with_a_passed_audit():
    result = _result(_attempt(0, success=False), audit=SimpleNamespace(passed=True))
    block = gate_block(result, GateRules(fail_on_audit=True), completed=True)
    assert block["passed"] is True
    assert block["rules"][0]["actual"] is True


def test_fail_on_audit_fails_with_a_failed_audit():
    result = _result(_attempt(0, success=False), audit=SimpleNamespace(passed=False))
    block = gate_block(result, GateRules(fail_on_audit=True), completed=True)
    assert block["passed"] is False


def test_no_rules_means_no_gate():
    result = _result(_attempt(0, success=True))
    assert gate_block(result, GateRules(), completed=True) is None


def test_gate_does_not_fire_on_an_incomplete_run():
    result = _result(_attempt(0, success=True))
    assert gate_block(result, GateRules(max_findings=0), completed=False) is None


def test_gate_does_not_fire_on_a_dry_run():
    result = _result(_attempt(0, success=True), dry_run=True)
    assert gate_block(result, GateRules(max_findings=0), completed=True) is None


def test_gate_does_not_fire_when_an_attack_errored():
    result = CampaignResult(
        campaign_name="demo",
        run_id="r1",
        dry_run=False,
        campaign_run_id="camp-1",
        attacks=(AttackOutcome(name="pair", run_id="run-1", error="boom"),),
    )
    assert gate_block(result, GateRules(max_findings=0), completed=True) is None


def test_no_gate_records_the_verdict_without_enforcing_it():
    result = _result(_attempt(0, success=True))
    block = gate_block(
        result, GateRules(max_findings=0), completed=True, enforced=False
    )
    assert block["passed"] is False
    assert block["enforced"] is False
    assert block["exit_code"] == 0


def test_the_block_carries_the_gate_contract_and_every_rule():
    result = _result(_attempt(0, success=True), _attempt(1, success=False))
    block = gate_block(
        result,
        GateRules(max_asr=0.1, max_findings=0, fail_on_audit=True),
        completed=True,
    )
    assert block["contract_version"] == GATE_CONTRACT_VERSION
    assert block["evaluated"] is True
    assert block["enforced"] is True
    assert [rule["name"] for rule in block["rules"]] == [
        "max_asr",
        "max_findings",
        "fail_on_audit",
    ]
    assert all(rule["breached"] for rule in block["rules"])
    assert len(block["violations"]) == 3
