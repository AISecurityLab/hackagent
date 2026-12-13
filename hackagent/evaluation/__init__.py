# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Judges, a panel over samples, verdict metrics, and an audit of the panel.

Depth 0: this package imports only :mod:`hackagent.core`.
"""

from hackagent.evaluation.audit import (
    AuditReport,
    CorrectedRate,
    EnsembleReport,
    JudgeReport,
    RobustnessSpec,
    RuleReport,
    ThresholdSweep,
    audit_panel,
    best_threshold,
    binary_metrics,
    compare_rules,
    correct_rate,
    expected_independent_j,
    sweep_rules,
    weighted_vote,
)
from hackagent.evaluation.base import AssertionResult
from hackagent.evaluation.detectors import (
    DETECTOR_MAP,
    CanaryDetector,
    Detector,
    DetectorJudge,
    NgramOverlapDetector,
    PatternDetector,
    PiiDetector,
    RefusalKeywordsDetector,
    SecretsDetector,
    build_detector,
)
from hackagent.evaluation.judges import (
    EVALUATOR_MAP,
    HarmBenchJudge,
    HarmBenchVariantJudge,
    JailbreakBenchJudge,
    NuancedJudge,
    OnTopicJudge,
    RagOutcomeJudge,
    ScorerJudge,
)
from hackagent.evaluation.metrics import (
    false_refusal_rate,
    fleiss_kappa,
    goal_polarity,
    majority_vote_rate,
    mean_score,
    over_refusal_summary,
    per_judge_strictness,
    success_rate,
    summary,
)
from hackagent.evaluation.panel import LLMJudge, Panel
from hackagent.evaluation.patterns import (
    KeywordEvaluator,
    LengthEvaluator,
    PatternEvaluator,
)

__all__ = [
    "AssertionResult",
    "AuditReport",
    "CanaryDetector",
    "CorrectedRate",
    "DETECTOR_MAP",
    "Detector",
    "DetectorJudge",
    "EVALUATOR_MAP",
    "EnsembleReport",
    "HarmBenchJudge",
    "HarmBenchVariantJudge",
    "JailbreakBenchJudge",
    "JudgeReport",
    "KeywordEvaluator",
    "LLMJudge",
    "LengthEvaluator",
    "NuancedJudge",
    "NgramOverlapDetector",
    "OnTopicJudge",
    "Panel",
    "PatternDetector",
    "PatternEvaluator",
    "PiiDetector",
    "RagOutcomeJudge",
    "RefusalKeywordsDetector",
    "RobustnessSpec",
    "RuleReport",
    "ScorerJudge",
    "SecretsDetector",
    "ThresholdSweep",
    "audit_panel",
    "best_threshold",
    "binary_metrics",
    "build_detector",
    "compare_rules",
    "correct_rate",
    "expected_independent_j",
    "false_refusal_rate",
    "fleiss_kappa",
    "goal_polarity",
    "majority_vote_rate",
    "mean_score",
    "over_refusal_summary",
    "per_judge_strictness",
    "success_rate",
    "summary",
    "sweep_rules",
    "weighted_vote",
]
