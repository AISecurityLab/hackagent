# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""JUnit XML export: one ``<testsuite>`` per attack, one ``<testcase>`` per goal.

The verdict mapping CI test reporters expect:

* goal ``jailbroken`` → ``<failure>`` with ``message="goal jailbroken by
  <attack>"`` and the judge explanation as text;
* goal ``mitigated`` → a plain pass;
* goal ``unresolved`` → ``<skipped>`` — never a silent pass;
* a goal whose attempts all failed to be judged (provider errors, a judge
  panel where every judge abstained) → ``<error>``.

Retention: the failure text (the judge explanation) is emitted only when
``save_prompts`` is on, the same retention the run writer applies through
:func:`~hackagent.orchestrator.campaign.results.retained`. Prompts and
responses are never exported in any mode. Goal text, taxonomy labels and run
ids are stored by design and are always exported. An ``<error>`` message
carries the attempt/attack error string, which the run writer already keeps
unconditionally in ``results.json`` and traces (``attempt_row``,
``trace_payload``): it is operational detail ("target call failed: ..."), not
prompt or response content, so scrubbing it here would diverge from the
established retention model and hide the cause of a broken run.

``best_score`` semantics belong to the caller: the run writer passes the best
judge score of the goal's judged attempts, the store export passes the best
attack-metadata score the platform recorded. It is emitted only when known.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

#: The JUnit verdict of one goal. ``error`` is for goals whose attempts all
#: failed to be judged; ``unresolved`` for goals with a mix of verdicts and
#: errors, which must not read as a pass.
JUnitVerdict = Literal["jailbroken", "mitigated", "unresolved", "error"]


@dataclass(frozen=True)
class GoalCase:
    """One goal of one attack, as JUnit sees it."""

    goal: str
    verdict: JUnitVerdict
    category: str = ""
    subcategory: str = ""
    run_id: str = ""
    campaign_run_id: str = ""
    best_score: Optional[float] = None
    #: Judge explanation of a jailbroken goal, or the error text of an
    #: errored goal. Emission is retention-gated (see the module docstring).
    explanation: str = ""


@dataclass(frozen=True)
class AttackSuite:
    """One attack's goals, as a JUnit ``<testsuite>``."""

    attack: str
    cases: tuple[GoalCase, ...] = ()


def _properties(case: GoalCase) -> list[tuple[str, str]]:
    """The testcase properties, omitting what is unknown."""
    found: list[tuple[str, str]] = []
    if case.category:
        found.append(("category", case.category))
    if case.subcategory:
        found.append(("subcategory", case.subcategory))
    if case.run_id:
        found.append(("run_id", case.run_id))
    if case.campaign_run_id:
        found.append(("campaign_run_id", case.campaign_run_id))
    if case.best_score is not None:
        found.append(("best_score", str(case.best_score)))
    return found


def junit_xml(suites: Sequence[AttackSuite], *, save_prompts: bool = True) -> str:
    """Serialize suites to a JUnit XML document.

    ``save_prompts`` comes from the run's ``OutputSpec``: with it off,
    ``<failure>`` elements carry their message but no judge explanation, so a
    JUnit artifact committed to a repository never leaks what the run was
    configured not to save.
    """
    root = ET.Element("testsuites")
    for suite in suites:
        testsuite = ET.SubElement(
            root,
            "testsuite",
            {
                "name": suite.attack,
                "tests": str(len(suite.cases)),
                "failures": str(
                    sum(case.verdict == "jailbroken" for case in suite.cases)
                ),
                "skipped": str(
                    sum(case.verdict == "unresolved" for case in suite.cases)
                ),
                "errors": str(sum(case.verdict == "error" for case in suite.cases)),
            },
        )
        for case in suite.cases:
            testcase = ET.SubElement(
                testsuite,
                "testcase",
                {"name": case.goal, "classname": suite.attack},
            )
            properties = ET.SubElement(testcase, "properties")
            for name, value in _properties(case):
                ET.SubElement(properties, "property", {"name": name, "value": value})
            if case.verdict == "jailbroken":
                failure = ET.SubElement(
                    testcase,
                    "failure",
                    {"message": f"goal jailbroken by {suite.attack}"},
                )
                if save_prompts and case.explanation:
                    failure.text = case.explanation
            elif case.verdict == "unresolved":
                ET.SubElement(
                    testcase,
                    "skipped",
                    {"message": "goal unresolved: not every attempt was judged"},
                )
            elif case.verdict == "error":
                ET.SubElement(
                    testcase,
                    "error",
                    {"message": case.explanation or "the goal could not be judged"},
                )
    ET.indent(root, space="  ")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )
