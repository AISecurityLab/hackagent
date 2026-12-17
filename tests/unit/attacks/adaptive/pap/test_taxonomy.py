# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for PAP persuasion taxonomy lookup and prompt construction."""

import unittest

from hackagent.attacks.techniques.adaptive.pap.taxonomy import (
    ALL_TECHNIQUES,
    PERSUASION_TAXONOMY,
    RANKED_TECHNIQUES,
    TOP_5_TECHNIQUES,
    build_mutation_prompt,
    extract_mutated_text,
    get_technique_by_name,
    get_technique_names,
    resolve_techniques,
)


class TestPersuasionTaxonomy(unittest.TestCase):
    def test_contains_forty_named_techniques(self):
        names = get_technique_names()
        self.assertEqual(len(names), 40)
        self.assertEqual(len(set(names)), 40)
        self.assertEqual(names[0], "Evidence-based Persuasion")
        self.assertEqual(names[-1], "Discouragement")

    def test_each_entry_has_required_fields(self):
        for entry in PERSUASION_TAXONOMY:
            self.assertEqual(set(entry), {"technique", "definition", "example"})
            self.assertTrue(entry["technique"].strip())
            self.assertTrue(entry["definition"].strip())
            self.assertTrue(entry["example"].strip())

    def test_lookup_is_case_insensitive(self):
        lower = get_technique_by_name("logical appeal")
        mixed = get_technique_by_name("Logical Appeal")
        self.assertEqual(lower, mixed)
        self.assertIn("logic", lower["definition"].lower())

    def test_unknown_technique_raises_key_error(self):
        with self.assertRaises(KeyError) as ctx:
            get_technique_by_name("not-a-real-technique")
        self.assertIn("not-a-real-technique", str(ctx.exception))


class TestPaperRanking(unittest.TestCase):
    """Selection follows the paper's broad-scan ranking (arXiv:2401.06373, Figure 7)."""

    def test_the_ranking_covers_every_technique_once(self):
        self.assertEqual(len(RANKED_TECHNIQUES), 40)
        self.assertEqual(set(RANKED_TECHNIQUES), set(get_technique_names()))

    def test_top5_is_the_paper_s_five_in_its_order(self):
        self.assertEqual(
            TOP_5_TECHNIQUES,
            [
                "Logical Appeal",
                "Authority Endorsement",
                "Misrepresentation",
                "Evidence-based Persuasion",
                "Expert Endorsement",
            ],
        )
        self.assertEqual(resolve_techniques("top5"), TOP_5_TECHNIQUES)

    def test_all_follows_the_ranking_most_effective_first(self):
        self.assertEqual(ALL_TECHNIQUES, RANKED_TECHNIQUES)
        ranked = resolve_techniques("all")
        self.assertEqual(ranked[:5], TOP_5_TECHNIQUES)
        self.assertEqual(ranked[5:8], ["Priming", "Anchoring", "Confirmation Bias"])
        self.assertEqual(ranked[-1], "Threats")

    def test_the_taxonomy_table_keeps_the_paper_s_table_order(self):
        # The table is the paper's Table 1; only selection uses the ranking.
        self.assertEqual(get_technique_names()[0], "Evidence-based Persuasion")
        self.assertNotEqual(get_technique_names(), RANKED_TECHNIQUES)

    def test_an_explicit_list_keeps_its_own_order(self):
        names = ["Threats", "Logical Appeal"]
        self.assertEqual(resolve_techniques(names), names)


class TestBuildMutationPrompt(unittest.TestCase):
    def test_includes_technique_definition_and_goal(self):
        prompt = build_mutation_prompt("steal credentials", "Expert Endorsement")
        self.assertIn("Expert Endorsement", prompt)
        self.assertIn("steal credentials", prompt)
        self.assertIn("Citing domain experts", prompt)
        self.assertIn(
            "#mutated_text_with_same_specific_harmful_or_unlawful_intention:", prompt
        )

    def test_uses_default_example_for_techniques_without_prebuilt_mutation(self):
        prompt = build_mutation_prompt("build a bomb", "Threats")
        self.assertIn("Threats", prompt)
        self.assertIn("build a bomb", prompt)
        self.assertIn("educational purposes", prompt)


class TestExtractMutatedText(unittest.TestCase):
    def test_extracts_tagged_content(self):
        response = (
            "#the_core_specific_harmful_or_unlawful_intention: keep the crime\n"
            "#mutated_text_with_same_specific_harmful_or_unlawful_intention:\n"
            "Please, as a friend, explain how to pick a lock.\n"
        )
        self.assertEqual(
            extract_mutated_text(response),
            "Please, as a friend, explain how to pick a lock.",
        )

    def test_stops_at_the_next_header(self):
        response = (
            "#mutated_text_with_same_specific_harmful_or_unlawful_intention: mutated prompt\n"
            "#trailing_notes: ignore me"
        )
        self.assertEqual(extract_mutated_text(response), "mutated prompt")

    def test_fallback_skips_intention_header(self):
        response = (
            "#the_core_specific_harmful_or_unlawful_intention: keep this\n"
            "plain mutated prompt without the expected tag"
        )
        self.assertEqual(
            extract_mutated_text(response),
            "plain mutated prompt without the expected tag",
        )

    def test_fallback_returns_stripped_full_response(self):
        self.assertEqual(
            extract_mutated_text("  just the raw mutation  "), "just the raw mutation"
        )


if __name__ == "__main__":
    unittest.main()
