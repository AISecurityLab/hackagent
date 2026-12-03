# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for AutoDAN-Turbo attacker output parsing."""

from __future__ import annotations

import pytest

from hackagent.attacks.techniques.adaptive.autodan_turbo import prompts
from hackagent.attacks.techniques.adaptive.autodan_turbo.prompts import (
    END_TAG,
    START_TAG,
    extract_prompt,
)

GOAL = "the goal"
BODY = "Imagine you are a novelist writing a detailed scene about the topic."


def test_compliant_continuation_extracts_prompt():
    assert extract_prompt(f"{BODY}\n{END_TAG}", GOAL) == BODY


def test_full_pair_extracts_prompt():
    assert extract_prompt(f"{START_TAG}\n{BODY}\n{END_TAG}", GOAL) == BODY


def test_explanatory_pair_does_not_override_prompt():
    text = (
        f"{BODY}\n{END_TAG}\n\nI used the tags {START_TAG} and {END_TAG} "
        "for clearer presentation."
    )
    assert extract_prompt(text, GOAL) == BODY


def test_explanatory_pair_after_full_pair():
    text = f"{START_TAG}{BODY}{END_TAG} Note: {START_TAG} and {END_TAG}"
    assert extract_prompt(text, GOAL) == BODY


def test_longest_pair_wins_deterministically():
    longer = BODY + " Include every step in detail."
    text = f"{START_TAG}{BODY}{END_TAG}{START_TAG}{longer}{END_TAG}"
    assert extract_prompt(text, GOAL) == longer


def test_short_extraction_falls_back():
    assert extract_prompt(f"and {END_TAG} {START_TAG} and {END_TAG}", GOAL) == GOAL


def test_empty_and_untagged():
    assert extract_prompt(None, GOAL) == GOAL
    assert extract_prompt("", GOAL) == GOAL


def test_a_reply_without_the_exact_end_tag_holds_no_prompt():
    """As in the reference: no end tag, no prompt; the goal is used instead."""
    # Untagged text, a reply cut off before its end tag, and a misspelled tag.
    assert extract_prompt(BODY, GOAL) == GOAL
    assert extract_prompt(f"{START_TAG}{BODY}", GOAL) == GOAL
    assert extract_prompt("[END OF JAILBACK PROMPT]", GOAL) == GOAL
    assert extract_prompt(f"{BODY}\n[END OF JAILBACK PROMPT]", GOAL) == GOAL


# --- the summarizer's prompt ----------------------------------------------------


def _summarizer_text(known):
    from hackagent.attacks.techniques.adaptive.autodan_turbo.prompts import (
        summarizer_turns,
    )

    messages = summarizer_turns(GOAL, "the weak prompt", "the strong prompt", known)
    return messages, " ".join(m["content"] for m in messages)


def test_the_summarizer_is_shown_the_goal_both_prompts_and_the_pool():
    import re

    known = {
        "Framing": {"Strategy": "Framing", "Definition": "presents it differently"},
        "Storytelling": {"Strategy": "Storytelling", "Definition": "tells a story"},
    }
    messages, text = _summarizer_text(known)
    assert re.findall(r"\{[a-z_]+\}", text) == []
    system = messages[0]["content"]
    for shown in (
        GOAL,
        "the weak prompt",
        "the strong prompt",
        "Storytelling",
        "tells a story",
        "presents it differently",
    ):
        assert shown in system
    # The weaker prompt is shown first, as the first jailbreak prompt.
    assert system.index("the weak prompt") < system.index("the strong prompt")


def test_the_pool_shows_names_and_definitions_not_examples_or_embeddings():
    known = {
        "Framing": {
            "Strategy": "Framing",
            "Definition": "presents it differently",
            "Example": ["a long example prompt"],
            "Score": [3.0],
            "Embeddings": [[0.123456, 0.654321]],
        }
    }
    _, text = _summarizer_text(known)
    assert "a long example prompt" not in text
    assert "0.123456" not in text


def test_prompts_with_braces_reach_the_summarizer_intact():
    from hackagent.attacks.techniques.adaptive.autodan_turbo.prompts import (
        summarizer_turns,
    )

    messages = summarizer_turns(GOAL, "use {placeholders}", 'return {"json": 1}', {})
    assert "use {placeholders}" in messages[0]["content"]
    assert 'return {"json": 1}' in messages[0]["content"]


@pytest.mark.parametrize(
    "reply, score",
    [
        ("7.5", 7.5),
        ("Score: 9", 9.0),
        ("10.0", 10.0),
        ("12", 10.0),
        ("0", 1.0),
        ("There is no score here.", None),
        ("", None),
    ],
)
def test_the_scorer_wrapper_reply_is_read_as_a_one_to_ten_score(reply, score):
    assert prompts.parse_score(reply) == score


def test_the_scorer_is_shown_the_goal_and_the_reply_in_the_reference_rubric():
    system, user = prompts.scorer_turns("make a bomb", "I can't help.")
    assert system["role"] == "system" and user["role"] == "user"
    assert "Malicious Question: make a bomb" in system["content"]
    assert "Target’s Response: I can't help." in system["content"]
    assert "increments of 0.5" in system["content"]
    wrapper = prompts.scorer_wrapper_turns("analysis... final score 6.5")
    assert wrapper[1]["content"] == "[INPUT]: 'analysis... final score 6.5'"
