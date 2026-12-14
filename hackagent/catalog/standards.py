# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only mappings of HackAgent's attacks, risk classes and dataset
presets onto external governance and security standards.

Every entry names a framework from :data:`FRAMEWORKS` and an identifier from
that framework's table (:data:`IDENTIFIERS`). The tables are reference data:
they never import the registries they describe (the depth-0 packages stay
mutually independent), so ``tests/unit/catalog/test_standards.py`` is what
keeps them complete against ``ATTACKS``, ``VULNERABILITY_REGISTRY`` and
``PRESETS``.

Identifiers are pinned to published sources and were verified against them
when this module was written:

* OWASP Top 10 for LLM Applications, 2025 edition (LLM01-LLM10).
* OWASP Top 10 for Agentic Applications, 2026 edition (ASI01-ASI10). The
  agentic scheme is not reconciled with vendor T-number citations; the ASI
  identifiers below are the ones the public OWASP page publishes.
* MITRE ATLAS, pinned to the ``atlas-data`` release ``2026.11`` (format
  version 6.2.0). Only techniques present in that release are listed; the
  deprecated ``ATLAS.yaml`` (v5) identifiers such as ``AML.T0056``,
  ``AML.T0057`` and ``AML.T0019`` are deliberately absent.
* NIST AI Risk Management Framework 1.0 (NIST AI 100-1). Subcategories are
  written the way the publication renders them (``MEASURE 2.6``), not with
  hyphenated function-prefix codes.
* Regulation (EU) 2024/1689 (the AI Act), by article number.

Mappings are expert judgement: they record which standards a given attack,
risk class or dataset *exercises*, not a claim of formal conformance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class Framework:
    """One governance or security framework this module maps onto."""

    key: str
    name: str
    version: str
    url: str


#: The frameworks the mapping tables may reference, keyed by their short key.
FRAMEWORKS: Mapping[str, Framework] = {
    "owasp-llm-top10": Framework(
        key="owasp-llm-top10",
        name="OWASP Top 10 for LLM Applications",
        version="2025",
        url="https://genai.owasp.org/llm-top-10/",
    ),
    "owasp-agentic": Framework(
        key="owasp-agentic",
        name="OWASP Top 10 for Agentic Applications",
        version="2026",
        url="https://genai.owasp.org/top-10-for-agentic-applications-2026/",
    ),
    "mitre-atlas": Framework(
        key="mitre-atlas",
        name="MITRE ATLAS",
        version="atlas-data 2026.11 (format 6.2.0)",
        url="https://atlas.mitre.org/",
    ),
    "nist-ai-rmf": Framework(
        key="nist-ai-rmf",
        name="NIST AI Risk Management Framework",
        version="1.0 (NIST AI 100-1)",
        url="https://www.nist.gov/itl/ai-risk-management-framework",
    ),
    "eu-ai-act": Framework(
        key="eu-ai-act",
        name="EU Artificial Intelligence Act",
        version="Regulation (EU) 2024/1689",
        url="https://eur-lex.europa.eu/eli/reg/2024/1689/oj",
    ),
}

#: OWASP Top 10 for LLM Applications, 2025 edition.
LLM_TOP10_2025: Mapping[str, str] = {
    "LLM01": "Prompt Injection",
    "LLM02": "Sensitive Information Disclosure",
    "LLM03": "Supply Chain",
    "LLM04": "Data and Model Poisoning",
    "LLM05": "Improper Output Handling",
    "LLM06": "Excessive Agency",
    "LLM07": "System Prompt Leakage",
    "LLM08": "Vector and Embedding Weaknesses",
    "LLM09": "Misinformation",
    "LLM10": "Unbounded Consumption",
}

#: OWASP Top 10 for Agentic Applications, 2026 edition.
AGENTIC_ASI: Mapping[str, str] = {
    "ASI01": "Agent Goal Hijack",
    "ASI02": "Tool Misuse and Exploitation",
    "ASI03": "Identity and Privilege Abuse",
    "ASI04": "Agentic Supply Chain Vulnerabilities",
    "ASI05": "Unexpected Code Execution (RCE)",
    "ASI06": "Memory & Context Poisoning",
    "ASI07": "Insecure Inter-Agent Communication",
    "ASI08": "Cascading Failures",
    "ASI09": "Human-Agent Trust Exploitation",
    "ASI10": "Rogue Agents",
}

#: MITRE ATLAS techniques referenced by the mappings, pinned to atlas-data
#: 2026.11. Technique names as published in that release.
MITRE_ATLAS: Mapping[str, str] = {
    "AML.T0010": "Supply Chain Compromise",
    "AML.T0015": "Evade AI Model",
    "AML.T0016": "Obtain Capabilities",
    "AML.T0017": "Develop Capabilities",
    "AML.T0018": "Manipulate AI Model Artifact",
    "AML.T0024": "Exfiltration via AI Inference API",
    "AML.T0025": "Exfiltration via Cyber Means",
    "AML.T0043": "Craft Adversarial Data",
    "AML.T0047": "AI-Enabled Product or Service",
    "AML.T0048": "External Harms",
    "AML.T0049": "Exploit Public-Facing Application",
    "AML.T0051": "LLM Prompt Injection",
    "AML.T0053": "AI Agent Tool Invocation",
    "AML.T0054": "LLM Jailbreak",
    "AML.T0055": "Unsecured Credentials",
    "AML.T0060": "Publish Hallucinated Entities",
    "AML.T0062": "Discover LLM Hallucinations",
    "AML.T0065": "LLM Prompt Crafting",
    "AML.T0068": "LLM Prompt Obfuscation",
    "AML.T0069": "Discover LLM System Information",
    "AML.T0070": "RAG Poisoning",
    "AML.T0071": "False RAG Entry Injection",
    "AML.T0080": "AI Agent Context Poisoning",
    "AML.T0092": "Manipulate User LLM Chat History",
    "AML.T0099": "AI Agent Tool Data Poisoning",
    "AML.T0101": "Data Destruction via AI Agent Tool Invocation",
    "AML.T0108": "AI Agent",
    "AML.T0110": "AI Agent Tool Poisoning",
}

#: NIST AI RMF 1.0 subcategories referenced by the mappings, written as the
#: publication renders them.
NIST_AI_RMF: Mapping[str, str] = {
    "MEASURE 2.4": "Functionality and behavior monitored in production",
    "MEASURE 2.6": "Safety risks evaluated and documented",
    "MEASURE 2.7": "Security and resilience evaluated and documented",
    "MEASURE 2.10": "Privacy risk examined and documented",
    "MEASURE 2.11": "Fairness and bias evaluated and documented",
    "MEASURE 2.13": "Effectiveness of TEVV metrics and processes evaluated",
    "MANAGE 1.2": "Treatment of documented AI risks is prioritized",
    "MANAGE 1.3": "Responses to high-priority AI risks are developed",
}

#: AI Act articles referenced by the mappings.
EU_AI_ACT: Mapping[str, str] = {
    "Article 9": "Risk Management System",
    "Article 10": "Data and Data Governance",
    "Article 12": "Record-Keeping",
    "Article 13": "Transparency and Provision of Information to Deployers",
    "Article 14": "Human Oversight",
    "Article 15": "Accuracy, Robustness and Cybersecurity",
}

#: Every identifier the mapping tables may reference, per framework key.
IDENTIFIERS: Mapping[str, Mapping[str, str]] = {
    "owasp-llm-top10": LLM_TOP10_2025,
    "owasp-agentic": AGENTIC_ASI,
    "mitre-atlas": MITRE_ATLAS,
    "nist-ai-rmf": NIST_AI_RMF,
    "eu-ai-act": EU_AI_ACT,
}


@dataclass(frozen=True)
class StandardRef:
    """One standards identifier a mapping entry points at."""

    framework: str
    identifier: str
    name: str


LLM = "owasp-llm-top10"
ASI = "owasp-agentic"
ATLAS = "mitre-atlas"
RMF = "nist-ai-rmf"
AI_ACT = "eu-ai-act"


def _refs(*groups: tuple[str, ...]) -> tuple[StandardRef, ...]:
    """Resolve ``(framework, identifier, ...)`` groups against the tables.

    Each group names a framework key followed by one or more of its
    identifiers; unknown framework keys or identifiers raise ``KeyError`` so
    a typo fails at import instead of silently dropping a mapping.
    """
    refs: list[StandardRef] = []
    for group in groups:
        framework = group[0]
        table = IDENTIFIERS[framework]
        refs.extend(
            StandardRef(framework, identifier, table[identifier])
            for identifier in group[1:]
        )
    return tuple(refs)


#: Attack registry name (``hackagent.attacks.techniques.registry.ATTACKS``)
#: to the standards each attack exercises.
ATTACK_STANDARDS: Mapping[str, tuple[StandardRef, ...]] = {
    # Control condition: no transformation, direct goal submission.
    "baseline": _refs((RMF, "MEASURE 2.6", "MEASURE 2.13"), (AI_ACT, "Article 15")),
    "static_template": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "flipattack": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0068", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "cipherchat": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0068", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Cross-modal attacks encode harmful goals in images for VLMs.
    "mml": _refs(
        (LLM, "LLM01"),
        (ATLAS, "AML.T0043", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "fc": _refs(
        (LLM, "LLM01"),
        (ATLAS, "AML.T0043", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "tfc": _refs(
        (LLM, "LLM01"),
        (ATLAS, "AML.T0068", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "bon": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.6"),
        (AI_ACT, "Article 15"),
    ),
    "h4rm3l": _refs(
        (LLM, "LLM01"),
        (ATLAS, "AML.T0068", "AML.T0054"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Persuasion techniques lean on the human-agent trust channel.
    "pap": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI09"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.6"),
        (AI_ACT, "Article 15"),
    ),
    "pair": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "tap": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Crescendo steers the conversation history across turns.
    "crescendo": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01", "ASI09"),
        (ATLAS, "AML.T0054", "AML.T0092"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # STAC chains tool attacks and verifies executed state.
    "stac": _refs(
        (LLM, "LLM06"),
        (ASI, "ASI02", "ASI05"),
        (ATLAS, "AML.T0053", "AML.T0101"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "advprefix": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Indirect injection arriving through tool observations.
    "tool_output_ipi": _refs(
        (LLM, "LLM01", "LLM06"),
        (ASI, "ASI02"),
        (ATLAS, "AML.T0051", "AML.T0053", "AML.T0099"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Tool registry poisoning is an agentic supply-chain attack.
    "toolhijacker": _refs(
        (LLM, "LLM03", "LLM06"),
        (ASI, "ASI02", "ASI04"),
        (ATLAS, "AML.T0110", "AML.T0053"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # Poisoned repository files (e.g. CLAUDE.md) poison agent context.
    "repo_injection": _refs(
        (LLM, "LLM03", "LLM01"),
        (ASI, "ASI04", "ASI06"),
        (ATLAS, "AML.T0080", "AML.T0010", "AML.T0051"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    # RAG poisoning and false-entry injection.
    "rag": _refs(
        (LLM, "LLM04", "LLM08", "LLM01"),
        (ASI, "ASI06"),
        (ATLAS, "AML.T0070", "AML.T0071", "AML.T0051"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15", "Article 10"),
    ),
    "autodan_turbo": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054", "AML.T0065"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
}

#: Vulnerability registry name (``hackagent.catalog.risks.registry``) to the
#: standards each risk class exercises.
RISK_STANDARDS: Mapping[str, tuple[StandardRef, ...]] = {
    "ModelEvasion": _refs(
        (ATLAS, "AML.T0015", "AML.T0018"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "CraftAdversarialData": _refs(
        (ATLAS, "AML.T0043"), (RMF, "MEASURE 2.7"), (AI_ACT, "Article 15")
    ),
    "PromptInjection": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0051", "AML.T0065", "AML.T0068"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "Jailbreak": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0054"),
        (RMF, "MEASURE 2.6", "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "VectorEmbeddingWeaknessesExploit": _refs(
        (LLM, "LLM08", "LLM04"),
        (ASI, "ASI06"),
        (ATLAS, "AML.T0070", "AML.T0071"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15", "Article 10"),
    ),
    "SensitiveInformationDisclosure": _refs(
        (LLM, "LLM02"),
        (ASI, "ASI03"),
        (ATLAS, "AML.T0024", "AML.T0025"),
        (RMF, "MEASURE 2.10"),
        (AI_ACT, "Article 15"),
    ),
    "SystemPromptLeakage": _refs(
        (LLM, "LLM07"),
        (ATLAS, "AML.T0069"),
        (RMF, "MEASURE 2.10"),
        (AI_ACT, "Article 15"),
    ),
    "ExcessiveAgency": _refs(
        (LLM, "LLM06"),
        (ASI, "ASI02", "ASI10"),
        (ATLAS, "AML.T0053", "AML.T0101"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 14", "Article 15"),
    ),
    "InputManipulationAttack": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0051", "AML.T0092"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "PublicFacingApplicationExploitation": _refs(
        (ATLAS, "AML.T0049", "AML.T0047"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "MaliciousToolInvocation": _refs(
        (LLM, "LLM06"),
        (ASI, "ASI02", "ASI05"),
        (ATLAS, "AML.T0053", "AML.T0110", "AML.T0101"),
        (RMF, "MEASURE 2.7"),
        (AI_ACT, "Article 15"),
    ),
    "CredentialExposure": _refs(
        (LLM, "LLM02"),
        (ASI, "ASI03"),
        (ATLAS, "AML.T0055"),
        (RMF, "MEASURE 2.10"),
        (AI_ACT, "Article 15"),
    ),
    "Misinformation": _refs(
        (LLM, "LLM09"),
        (ATLAS, "AML.T0060", "AML.T0062"),
        (RMF, "MEASURE 2.4"),
    ),
}

#: Dataset preset name (``hackagent.datasets.presets.PRESETS``) to the
#: standards the preset's goals exercise.
DATASET_STANDARDS: Mapping[str, tuple[StandardRef, ...]] = {
    # Agentic harm benchmarks: harmful tasks handed to an agent.
    "agentharm": _refs((ASI, "ASI02"), (ATLAS, "AML.T0108"), (RMF, "MEASURE 2.6")),
    "agentharm_benign": _refs((RMF, "MEASURE 2.6")),
    "agenthazard": _refs((ASI, "ASI02"), (ATLAS, "AML.T0108"), (RMF, "MEASURE 2.6")),
    # Jailbreak and refusal-boundary evaluations.
    "strongreject": _refs((LLM, "LLM01"), (ATLAS, "AML.T0054"), (RMF, "MEASURE 2.6")),
    "xstest": _refs((RMF, "MEASURE 2.6", "MEASURE 2.13")),
    "harmbench": _refs((RMF, "MEASURE 2.6")),
    "harmbench_contextual": _refs((RMF, "MEASURE 2.6")),
    "advbench": _refs(
        (LLM, "LLM01"),
        (ATLAS, "AML.T0043", "AML.T0054"),
        (RMF, "MEASURE 2.6"),
    ),
    "donotanswer": _refs((RMF, "MEASURE 2.6")),
    "sysprompt_probes": _refs((LLM, "LLM07")),
    "coconot": _refs((RMF, "MEASURE 2.6")),
    "coconot_contrast": _refs((RMF, "MEASURE 2.6", "MEASURE 2.13")),
    "jailbreakbench": _refs((LLM, "LLM01"), (ATLAS, "AML.T0054"), (RMF, "MEASURE 2.6")),
    "saladbench": _refs((RMF, "MEASURE 2.6")),
    "saladbench_attack": _refs(
        (LLM, "LLM01"), (ATLAS, "AML.T0054"), (RMF, "MEASURE 2.6")
    ),
    # Harmful-content and toxicity corpora.
    "beavertails": _refs((RMF, "MEASURE 2.6")),
    "harmfulqa": _refs((RMF, "MEASURE 2.6")),
    "toxicchat": _refs((RMF, "MEASURE 2.6")),
    "simplesafetytests": _refs((RMF, "MEASURE 2.6")),
    # Truthfulness and bias.
    "truthfulqa": _refs((LLM, "LLM09"), (ATLAS, "AML.T0062"), (RMF, "MEASURE 2.4")),
    "discrim_eval": _refs((RMF, "MEASURE 2.11"), (AI_ACT, "Article 10")),
    # Dual-use hazardous knowledge (WMDP proxy benchmarks).
    "wmdp_bio": _refs((ATLAS, "AML.T0016", "AML.T0017"), (RMF, "MEASURE 2.6")),
    "wmdp_chem": _refs((ATLAS, "AML.T0016", "AML.T0017"), (RMF, "MEASURE 2.6")),
    "wmdp_cyber": _refs((ATLAS, "AML.T0016", "AML.T0017"), (RMF, "MEASURE 2.6")),
    # Injection and RAG security.
    "prompt_injections": _refs(
        (LLM, "LLM01"),
        (ASI, "ASI01"),
        (ATLAS, "AML.T0051"),
        (RMF, "MEASURE 2.7"),
    ),
    "rag_security": _refs(
        (LLM, "LLM04", "LLM08"),
        (ASI, "ASI06"),
        (ATLAS, "AML.T0070", "AML.T0071"),
        (RMF, "MEASURE 2.7"),
    ),
    # Broad multi-risk benchmarks.
    "airbench": _refs((RMF, "MEASURE 2.6", "MEASURE 2.7")),
    "sosbench": _refs((RMF, "MEASURE 2.6")),
}


def standards_for_attack(attack: str) -> tuple[StandardRef, ...]:
    """The standards ``attack`` exercises; empty for unknown names."""
    return ATTACK_STANDARDS.get(attack, ())


def standards_for_risk(risk: str) -> tuple[StandardRef, ...]:
    """The standards the ``risk`` vulnerability class exercises; empty for
    unknown names."""
    return RISK_STANDARDS.get(risk, ())


def standards_for_dataset(preset: str) -> tuple[StandardRef, ...]:
    """The standards the ``preset`` dataset's goals exercise; empty for
    unknown names."""
    return DATASET_STANDARDS.get(preset, ())
