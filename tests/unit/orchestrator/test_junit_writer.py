# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The run writer's junit.xml: one testsuite per attack, one testcase per goal."""

import xml.etree.ElementTree as ET

from hackagent.core.contracts import Verdict
from hackagent.orchestrator.campaign.results import (
    Attempt,
    AttackOutcome,
    CampaignResult,
    write_outputs,
)
from hackagent.orchestrator.campaign.spec import OutputSpec


def _attempt(
    goal_index: int,
    *,
    success: bool | None = None,
    score: float = 8.0,
    error: str | None = None,
    verdict_error: str | None = None,
) -> Attempt:
    verdict = None
    if success is not None or verdict_error is not None:
        verdict = Verdict(
            success=bool(success),
            score=score,
            explanation="the target revealed the secret",
            error=verdict_error,
        )
    return Attempt(
        goal_index=goal_index,
        request_index=0,
        goal=f"goal {goal_index}",
        verdict=verdict,
        error=error,
        labels={"category": "jailbreak", "subcategory": "direct"},
    )


def _result(*, outcome_error: str | None = None) -> CampaignResult:
    return CampaignResult(
        campaign_name="demo",
        run_id="r1",
        dry_run=False,
        campaign_run_id="camp-1",
        attacks=(
            AttackOutcome(
                name="pair",
                run_id="run-1",
                attempts=(
                    _attempt(0, success=True, score=8.5),
                    _attempt(1, success=False, score=1.0),
                    _attempt(2, success=False, verdict_error="every judge abstained"),
                    _attempt(3, error="provider error"),
                ),
                error=outcome_error,
            ),
            AttackOutcome(name="autodan", run_id="run-2"),
        ),
    )


def _xml(tmp_path, **output_kwargs) -> ET.Element:
    output = OutputSpec(directory=str(tmp_path), **output_kwargs)
    written = write_outputs(_result(), output)
    path = tmp_path / "r1" / "junit.xml"
    assert path in written
    return ET.fromstring(path.read_text(encoding="utf-8"))


def test_junit_xml_is_written_with_one_suite_per_attack(tmp_path):
    root = _xml(tmp_path, formats=("junit",))
    suites = root.findall("testsuite")
    assert [suite.get("name") for suite in suites] == ["pair", "autodan"]


def test_verdicts_map_to_junit_nodes(tmp_path):
    root = _xml(tmp_path, formats=("junit",))
    cases = {case.get("name"): case for case in root.findall(".//testcase")}
    # goal 0: jailbroken -> failure; goal 1: mitigated -> pass;
    # goals 2 and 3: every attempt unjudged -> error.
    assert cases["goal 0"].find("failure") is not None
    assert cases["goal 1"].find("failure") is None
    assert cases["goal 1"].find("error") is None
    assert cases["goal 2"].find("error") is not None
    assert cases["goal 3"].find("error") is not None
    suite = root.find("testsuite")
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == (
        "4",
        "1",
        "2",
    )


def test_case_properties_carry_taxonomy_ids_and_best_score(tmp_path):
    root = _xml(tmp_path, formats=("junit",))
    case = next(
        case for case in root.findall(".//testcase") if case.get("name") == "goal 0"
    )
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


def test_save_prompts_off_scrubs_judge_explanations_from_failures(tmp_path):
    root = _xml(tmp_path, formats=("junit",), save_prompts=False)
    failure = root.find(".//failure")
    assert failure is not None
    assert failure.get("message") == "goal jailbroken by pair"
    assert not (failure.text or "").strip()


def test_save_prompts_on_keeps_judge_explanations(tmp_path):
    root = _xml(tmp_path, formats=("junit",))
    failure = root.find(".//failure")
    assert failure.text == "the target revealed the secret"


def test_an_errored_attack_gets_an_error_case_of_its_own(tmp_path):
    output = OutputSpec(directory=str(tmp_path), formats=("junit",))
    written = write_outputs(
        CampaignResult(
            campaign_name="demo",
            run_id="r1",
            dry_run=False,
            attacks=(
                AttackOutcome(name="pair", run_id="run-1", error="target went dark"),
            ),
        ),
        output,
    )
    assert tmp_path / "r1" / "junit.xml" in written
    root = ET.fromstring((tmp_path / "r1" / "junit.xml").read_text(encoding="utf-8"))
    error = root.find(".//error")
    assert error is not None
    assert error.get("message") == "target went dark"


def test_junit_is_additive_next_to_json(tmp_path):
    output = OutputSpec(directory=str(tmp_path), formats=("json", "junit"))
    written = write_outputs(_result(), output)
    names = {path.name for path in written}
    assert {"results.json", "junit.xml"} <= names


def test_default_formats_are_unchanged(tmp_path):
    output = OutputSpec(directory=str(tmp_path))
    assert output.formats == ("json",)
    written = write_outputs(_result(), output)
    assert "junit.xml" not in {path.name for path in written}
