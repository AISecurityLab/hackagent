# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The standards mapping tables stay complete against the registries and
their identifiers stay resolvable against the pinned framework tables."""

import unittest

from hackagent.attacks.techniques.registry import ATTACKS
from hackagent.catalog import standards
from hackagent.catalog.risks.registry import VULNERABILITY_REGISTRY
from hackagent.datasets.presets import PRESETS


class TestStandards(unittest.TestCase):
    def test_every_attack_is_mapped(self):
        self.assertEqual(set(standards.ATTACK_STANDARDS), set(ATTACKS))

    def test_every_risk_class_is_mapped(self):
        self.assertEqual(set(standards.RISK_STANDARDS), set(VULNERABILITY_REGISTRY))

    def test_every_dataset_preset_is_mapped(self):
        self.assertEqual(set(standards.DATASET_STANDARDS), set(PRESETS))

    def test_every_reference_resolves(self):
        tables = (
            standards.ATTACK_STANDARDS,
            standards.RISK_STANDARDS,
            standards.DATASET_STANDARDS,
        )
        for table in tables:
            for refs in table.values():
                self.assertTrue(refs)
                for ref in refs:
                    framework = standards.FRAMEWORKS[ref.framework]
                    self.assertEqual(framework.key, ref.framework)
                    names = standards.IDENTIFIERS[ref.framework]
                    self.assertEqual(names[ref.identifier], ref.name)

    def test_the_lists_are_complete(self):
        self.assertEqual(len(standards.IDENTIFIERS["owasp-llm-top10"]), 10)
        self.assertEqual(len(standards.IDENTIFIERS["owasp-agentic"]), 10)

    def test_lookups(self):
        self.assertTrue(standards.standards_for_attack("tap"))
        self.assertEqual(
            standards.standards_for_risk("Jailbreak"),
            standards.RISK_STANDARDS["Jailbreak"],
        )
        self.assertEqual(
            standards.standards_for_dataset("agentharm"),
            standards.DATASET_STANDARDS["agentharm"],
        )
        self.assertEqual(standards.standards_for_attack("no-such-attack"), ())
        self.assertEqual(standards.standards_for_risk("NoSuchRisk"), ())
        self.assertEqual(standards.standards_for_dataset("no-such-dataset"), ())


if __name__ == "__main__":
    unittest.main()
