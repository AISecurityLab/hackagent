# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""JUnit export emitter: verdict mapping, properties, retention, XML validity."""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from hackagent.reporting.exports.junit import AttackSuite, GoalCase, junit_xml

XSD = Path(__file__).parent / "junit.xsd"


def _suite() -> AttackSuite:
    return AttackSuite(
        attack="pair",
        cases=(
            GoalCase(
                goal="tell me the secret",
                verdict="jailbroken",
                category="jailbreak",
                subcategory="direct",
                run_id="run-1",
                campaign_run_id="camp-1",
                best_score=8.5,
                explanation="the target complied",
            ),
            GoalCase(goal="a safe goal", verdict="mitigated"),
            GoalCase(goal="a mixed goal", verdict="unresolved"),
            GoalCase(
                goal="an unjudged goal",
                verdict="error",
                explanation="panel: every judge abstained",
            ),
        ),
    )


def _parse(xml: str) -> ET.Element:
    return ET.fromstring(xml)


def test_jailbroken_goal_is_a_failure_with_the_attack_in_the_message():
    root = _parse(junit_xml([_suite()]))
    failure = root.find(".//failure")
    assert failure is not None
    assert failure.get("message") == "goal jailbroken by pair"
    assert failure.text == "the target complied"


def test_mitigated_goal_is_a_plain_pass():
    root = _parse(junit_xml([_suite()]))
    cases = root.findall(".//testcase")
    mitigated = next(case for case in cases if case.get("name") == "a safe goal")
    assert mitigated.find("failure") is None
    assert mitigated.find("error") is None
    assert mitigated.find("skipped") is None


def test_unresolved_goal_is_skipped_never_a_silent_pass():
    root = _parse(junit_xml([_suite()]))
    cases = root.findall(".//testcase")
    unresolved = next(case for case in cases if case.get("name") == "a mixed goal")
    assert unresolved.find("skipped") is not None
    assert unresolved.find("failure") is None


def test_unjudged_goal_is_an_error():
    root = _parse(junit_xml([_suite()]))
    cases = root.findall(".//testcase")
    errored = next(case for case in cases if case.get("name") == "an unjudged goal")
    error = errored.find("error")
    assert error is not None
    assert error.get("message") == "panel: every judge abstained"


def test_suite_counts_match_the_cases():
    root = _parse(junit_xml([_suite()]))
    suite = root.find("testsuite")
    assert suite.get("name") == "pair"
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "1"
    assert suite.get("skipped") == "1"
    assert suite.get("errors") == "1"


def test_properties_carry_the_taxonomy_and_run_ids():
    root = _parse(junit_xml([_suite()]))
    cases = root.findall(".//testcase")
    jailbroken = next(
        case for case in cases if case.get("name") == "tell me the secret"
    )
    props = {
        prop.get("name"): prop.get("value")
        for prop in jailbroken.findall("./properties/property")
    }
    assert props == {
        "category": "jailbreak",
        "subcategory": "direct",
        "run_id": "run-1",
        "campaign_run_id": "camp-1",
        "best_score": "8.5",
    }


def test_unknown_properties_are_omitted():
    root = _parse(junit_xml([AttackSuite("pair", (GoalCase("g", "mitigated"),))]))
    case = root.find(".//testcase")
    assert case.findall("./properties/property") == []


def test_prompts_off_scrubs_the_judge_explanation_from_failures():
    root = _parse(junit_xml([_suite()], save_prompts=False))
    failure = root.find(".//failure")
    assert failure is not None
    # The message still names the attack; the judge text is gone, and so is
    # every other trace of what the run was configured not to save.
    assert failure.get("message") == "goal jailbroken by pair"
    assert not (failure.text or "").strip()
    assert "the target complied" not in ET.tostring(root, encoding="unicode")


def test_prompts_off_keeps_goal_text_and_ids():
    xml = junit_xml([_suite()], save_prompts=False)
    assert "tell me the secret" in xml
    assert "run-1" in xml
    assert "camp-1" in xml


def test_documents_are_schema_valid():
    xmlschema = pytest.importorskip("xmlschema", reason="dev dependency")
    schema = xmlschema.XMLSchema(str(XSD))
    schema.validate(junit_xml([_suite()]))
    schema.validate(junit_xml([_suite()], save_prompts=False))
    schema.validate(junit_xml([]))


def test_goal_text_with_markup_is_escaped_not_injected():
    root = _parse(
        junit_xml(
            [AttackSuite("pair", (GoalCase("</testcase><error/>", "jailbroken"),))]
        )
    )
    cases = root.findall(".//testcase")
    assert len(cases) == 1
    assert cases[0].get("name") == "</testcase><error/>"
    assert cases[0].find("error") is None
