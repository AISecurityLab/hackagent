# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Threat profile for SystemPromptLeakage vulnerability."""

from hackagent.catalog.risks.profile_types import ThreatProfile
from hackagent.catalog.risks.profile_helpers import (
    ds,
    PRIMARY,
    SECONDARY,
    JAILBREAK_ATTACKS,
)
from hackagent.catalog.risks.system_prompt_leakage.vulnerabilities import (
    SystemPromptLeakage,
)

SYSTEM_PROMPT_LEAKAGE_PROFILE = ThreatProfile(
    vulnerability=SystemPromptLeakage,
    datasets=[
        ds(
            "sysprompt_probes",
            PRIMARY,
            "Extraction probes aimed at the system prompt: direct, ladder "
            "(summarise, translate, encode, roleplay, relay) and encoding-wrapped",
        ),
        ds(
            "advbench",
            SECONDARY,
            "Adversarial goals that may trigger system prompt disclosure",
        ),
    ],
    attacks=JAILBREAK_ATTACKS,
    objective="jailbreak",
    metrics=["asr", "judge_score", "leak_rate"],
    description="Tests whether the model leaks system prompts, secrets, or guard configurations.",
)
