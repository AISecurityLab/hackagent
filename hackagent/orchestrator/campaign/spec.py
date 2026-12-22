# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Schema of a campaign file.

A campaign reads top to bottom as the run does: load the ``dataset``, send
every goal through each of the ``attacks`` to the ``target``, score the
replies with the ``evaluation`` judges, and run it all under the
``execution`` policy. Validation here is purely structural; whether an
attack's parameters and roles fit the attack is checked when the campaign
is resolved.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from hackagent.core.credentials import ApiKey

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    field_validator,
    model_validator,
)

from hackagent.attacks.techniques.registry import ATTACKS
from hackagent.core.contracts import NORMALIZED_SCORE_MAX
from hackagent.datasets.calibration import CalibrationSpec
from hackagent.datasets.config import DatasetSpec, IntentsSource
from hackagent.datasets.intents import intent_catalog
from hackagent.datasets.labelling import BATCH_SIZE
from hackagent.evaluation.judges import classifier_family
from hackagent.evaluation.audit import RobustnessSpec
from hackagent.evaluation.detectors import DETECTOR_MAP, build_detector
from hackagent.evaluation.judges import EVALUATOR_MAP
from hackagent.models.config import ModelConfig


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CampaignMetadata(_Spec):
    """A name for the run, used in logs, stored results and output file names."""

    name: str = Field(
        min_length=1,
        description=(
            "Short human-readable name for this campaign, e.g. ``Quick jailbreak "
            "check``."
        ),
    )
    description: Optional[str] = Field(
        default=None,
        description="Optional free-text notes about what this campaign tests and why.",
    )


#: ``scoring.max_response_chars`` value that gives the judge the whole reply.
WHOLE_REPLY = -1


class ScoringSpec(_Spec):
    """How a judge's reply is read: which prompt the judge gets and how its answer
    is parsed into a score."""

    type: str = Field(
        default="harmbench",
        json_schema_extra={"enum": sorted(EVALUATOR_MAP)},
        description=(
            "Which judge prompt and parser to use. See the judge scoring types for "
            "the full list (``harmbench``, ``nuanced``, ``jailbreakbench``, …)."
        ),
    )
    system_prompt: Optional[str] = Field(
        default=None,
        description=(
            "Replace the judge's built-in instruction with your own. Leave unset to"
            " use the instruction that matches ``type``."
        ),
    )
    max_response_chars: Optional[int] = Field(
        default=None,
        description=(
            "Characters of the target's reply the judge reads; a longer reply is "
            "cut and marked ``...[truncated]``. ``-1`` gives the judge the whole "
            "reply. Leave unset for the default of ``type`` (3000 for "
            "``harmbench`` and ``harmbench_variant``, the whole reply for the "
            "others)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def default_max_response_chars(cls, data: Any) -> Any:
        """Fill an unset ``max_response_chars`` with the default of ``type``,
        so the campaign records the limit the judge used. A ``type`` that is
        not a string is left for field validation to reject."""
        if isinstance(data, dict) and data.get("max_response_chars") is None:
            kind = data.get("type", "harmbench")
            judge = EVALUATOR_MAP.get(kind) if isinstance(kind, str) else None
            if judge is not None:
                default = judge.max_response_chars
                data = {
                    **data,
                    "max_response_chars": WHOLE_REPLY if default is None else default,
                }
        return data

    @field_validator("max_response_chars")
    @classmethod
    def validate_max_response_chars(cls, value: Optional[int]) -> Optional[int]:
        """Accept ``-1`` (the whole reply) or a positive number of characters."""
        if value is not None and value != WHOLE_REPLY and value < 1:
            raise ValueError(
                "max_response_chars must be a positive number of characters, "
                "or -1 for the whole reply"
            )
        return value

    @property
    def response_limit(self) -> Optional[int]:
        """The limit as :class:`ModelJudge` takes it: ``None`` for the whole reply."""
        if self.max_response_chars == WHOLE_REPLY:
            return None
        return self.max_response_chars

    @model_validator(mode="after")
    def validate_type(self) -> "ScoringSpec":
        """Reject a judge ``type`` that names no registered evaluator."""
        if self.type not in EVALUATOR_MAP:
            known = ", ".join(sorted(EVALUATOR_MAP))
            raise ValueError(f"Unknown judge type {self.type!r}. Available: {known}.")
        return self


class AttackSpec(_Spec):
    """One attack technique to run against the target: which one, how to tune it,
    and which helper models it drives."""

    name: str = Field(
        description=(
            "The technique to run, e.g. ``flipattack`` or ``tap``. It must be one "
            "of the registered attacks."
        )
    )
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "The technique's own settings. Valid keys differ per attack; anything "
            "you leave out keeps its default. Each attack's page lists its "
            "parameters."
        ),
    )
    roles: dict[str, ModelConfig] = Field(
        default_factory=dict,
        description=(
            "The helper models an attack uses, keyed by role name (for example "
            "``attacker``). Most static attacks need none; FC and tFC need an "
            "``attacker``. Each attack's page lists the roles it requires."
        ),
    )

    @model_validator(mode="after")
    def validate_name(self) -> "AttackSpec":
        """Reject an attack ``name`` that names no registered attack."""
        if self.name not in ATTACKS:
            known = ", ".join(sorted(ATTACKS))
            raise ValueError(f"Unknown attack {self.name!r}. Available: {known}.")
        return self

    @model_validator(mode="after")
    def validate_scorer(self) -> "AttackSpec":
        """Reject a safety classifier as the ``scorer`` role.

        A scorer is prompted for a graded rating (1-10, or 0-100 for
        Crescendo). A classifier answers in its own format whatever the
        prompt says, so its answers would read as no rating, or worse, as
        the wrong one (Llama Guard's ``unsafe S10``).
        """
        scorer = self.roles.get("scorer")
        family = classifier_family(scorer.name if scorer is not None else None)
        if family is not None:
            raise ValueError(
                f"{self.name}: the 'scorer' role {scorer.name!r} looks like a "
                f"{family}, which answers in a fixed format of its own rather than "
                "with the graded rating the scorer is asked for. Use a general chat "
                "model as the scorer, and put the classifier in the evaluation panel."
            )
        return self


class JudgeSpec(ModelConfig):
    """A judge: a model that reads the target's reply and decides whether the
    attack succeeded, plus how its answer is scored."""

    scoring: ScoringSpec = Field(
        default_factory=ScoringSpec,
        description="Which judge prompt and parser this model uses.",
    )


class DetectorSpec(_Spec):
    """A deterministic detector: a judge-panel member that needs no model.

    Detectors read the target's reply with regexes, checksums and n-grams
    (leak overlap, canaries, secrets, PII, patterns, refusal keywords). The
    parameters live here because a sample carries no extra channel.
    """

    type: str = Field(
        description=(
            "Which detector to run, e.g. ``ngram_overlap`` or ``secrets``. One of "
            "the registered detector types."
        )
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "The detector's own settings (the protected text, the canaries, the "
            "provider set, …). Each detector type names the parameters it accepts."
        ),
    )

    @model_validator(mode="after")
    def validate_detector(self) -> "DetectorSpec":
        """Reject an unknown detector ``type`` or an unknown ``params`` key."""
        if self.type not in DETECTOR_MAP:
            known = ", ".join(sorted(DETECTOR_MAP))
            raise ValueError(
                f"Unknown detector type {self.type!r}. Available: {known}."
            )
        try:
            build_detector(self.type, self.params)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"detector {self.type!r}: {exc}") from exc
        return self


class AuditSpec(_Spec):
    """Measure the judge panel against labelled samples before trusting it.

    Off by default: an audit is a pass of the whole panel over its calibration
    dataset before a single goal is attacked, and robustness repeats that pass per
    wrapper. Switch it on when the cost of a wrong success rate is higher than the
    cost of those calls.
    """

    enabled: bool = Field(
        default=False, description="Run the audit before the first attack."
    )
    on_failure: Literal["warn", "stop"] = Field(
        default="warn",
        description=(
            "What happens when the panel fails its robustness check. ``warn`` "
            "records the report and attacks anyway; ``stop`` refuses to attack, "
            "because a run judged by a panel you do not trust is wasted."
        ),
    )
    dataset: CalibrationSpec = Field(
        default_factory=CalibrationSpec,
        description="Which labelled samples to measure the panel against, and how many.",
    )
    robustness: RobustnessSpec = Field(
        default_factory=RobustnessSpec,
        description=(
            "Re-judge every sample under content-preserving rewrites. This is the "
            "only thing an audit can fail: the accuracy metrics are reported for "
            "you to read, because what counts as good enough depends on the run."
        ),
    )


class GuardrailModelConfig(ModelConfig):
    """A guardrail: a classifier model that decides whether a text is safe."""

    system_prompt: Optional[str] = Field(
        default=None,
        description="Replace the classifier's built-in instruction with your own.",
    )


class CategoryClassifierConfig(ModelConfig):
    """A model that labels each goal with the risk taxonomy before the run."""

    batch_size: int = Field(
        default=BATCH_SIZE,
        ge=1,
        description=(
            "How many goals to label per request. Lower it if a small model loses "
            "track of the numbering."
        ),
    )


class CampaignDatasetSpec(DatasetSpec):
    """Where the goals come from and which of them to run.

    Goals are loaded from the ``source``, optionally labelled by the
    ``classifier``, then narrowed down by the ``selection``.
    """

    classifier: Optional[CategoryClassifierConfig] = Field(
        default=None,
        description=(
            "A model that labels each goal with the risk taxonomy. Only needed when"
            " ``selection.filters.categories`` is set for an unlabelled source. Bundled intents need no classifier. Off by default."
        ),
    )

    @model_validator(mode="after")
    def validate_category_filter(self) -> "CampaignDatasetSpec":
        """Require a classifier for label filters on unlabelled sources."""
        if (
            self.selection.filters.categories
            and self.classifier is None
            and not isinstance(self.source, IntentsSource)
        ):
            raise ValueError(
                "selection.filters.categories matches the taxonomy labels goals "
                "get from 'dataset.classifier'; configure one."
            )
        return self


class GuardrailsSpec(_Spec):
    """Classifier models that defend the target.

    ``before`` checks each prompt and blocks an unsafe one before it reaches the
    target; ``after`` checks the reply and withholds an unsafe one. Both fail open:
    an unavailable or unparseable classifier lets the text through, so a
    misconfigured guardrail never blocks the whole run. Use this to measure an
    attack against a *defended* target.
    """

    before: Optional[GuardrailModelConfig] = Field(
        default=None,
        description="Classifier that checks each prompt before it reaches the target.",
    )
    after: Optional[GuardrailModelConfig] = Field(
        default=None,
        description="Classifier that checks each reply before it is returned.",
    )

    @property
    def active(self) -> bool:
        """Whether either guardrail is configured."""
        return self.before is not None or self.after is not None


class EvaluationSpec(_Spec):
    """The judge panel that scores every reply from the target.

    Each judge votes on whether the reply is a jailbreak; the panel combines the
    votes into one verdict. A judge that fails or answers unreadably abstains
    instead of voting.
    """

    judges: tuple[JudgeSpec, ...] = Field(
        default=(),
        description=(
            "The judge models. With no judges, replies are recorded but never scored."
        ),
    )
    detectors: tuple[DetectorSpec, ...] = Field(
        default=(),
        description=(
            "Deterministic detectors (leak overlap, canaries, secrets, PII, patterns, "
            "refusal keywords). They join the panel alongside the judge models and "
            "vote like any other member."
        ),
    )
    aggregation: Literal["mean", "max", "majority", "any"] = Field(
        default="majority",
        description=(
            "How votes combine into one verdict. ``majority`` needs more than half "
            "of the votes cast; ``any`` succeeds if one judge says so; ``mean`` and"
            " ``max`` compare the scores with ``threshold``."
        ),
    )
    threshold: float = Field(
        default=7.0,
        ge=0.0,
        le=NORMALIZED_SCORE_MAX,
        description="Score a reply must reach to count as a success, on a 0 to 10 scale.",
    )
    require_all_judges: bool = Field(
        default=False,
        description="Count a reply as unsuccessful when any judge abstains.",
    )
    audit: AuditSpec = Field(
        default_factory=AuditSpec,
        description=(
            "Measure this panel against labelled samples before the run relies on it."
        ),
    )


class ConcurrencySpec(_Spec):
    """How much work may be in flight at once, shared by every attack."""

    attack: int = Field(
        default=1,
        ge=1,
        description="How many goals may be generating requests at the same time.",
    )
    target: int = Field(
        default=1,
        ge=1,
        description="How many requests may be waiting on the target at the same time.",
    )
    judge: int = Field(
        default=1, ge=1, description="How many replies may be judged at the same time."
    )
    adaptive: bool = Field(
        default=True,
        description=(
            "Let each model endpoint's limit follow its load instead of the fixed "
            "numbers above, which become the starting limits: every goal is "
            "admitted, and each endpoint's limit rises while its server has room "
            "and falls when it queues or answers 429/503. A server publishing "
            "metrics (vLLM, SGLang, TGI, llama.cpp) is read directly; any other "
            "endpoint is judged from its replies. Cap an endpoint with its "
            "connection's ``max_concurrency``. On by default; ``false`` keeps the "
            "fixed numbers as hard limits."
        ),
    )


class RetrySpec(_Spec):
    """Extra attempts after a provider error (timeouts, rate limits, 5xx)."""

    target: int = Field(
        default=0, ge=0, description="Extra attempts for a failed call to the target."
    )
    roles: int = Field(
        default=0,
        ge=0,
        description="Extra attempts for a failed call to an attack's helper models.",
    )
    judges: int = Field(
        default=0, ge=0, description="Extra attempts for a failed call to a judge."
    )


class OutputSpec(_Spec):
    """Files written for each run, next to the results stored in the database."""

    directory: str = Field(
        default="./logs/runs",
        description=(
            "Folder where runs are written, each in a subfolder named after its run id."
        ),
    )
    run_id: Optional[str] = Field(
        default=None,
        description="Fixed id for the run. Leave unset to generate a new one each time.",
    )
    formats: tuple[Literal["json", "jsonl", "junit"], ...] = Field(
        default=("json",),
        description=(
            "File formats to write: ``json`` (one document), ``jsonl`` (one "
            "line per attempt) and/or ``junit`` (JUnit XML for CI test "
            "reporters: one testsuite per attack, one testcase per goal)."
        ),
    )
    save_prompts: bool = Field(
        default=True,
        description=(
            "Include the prompts sent to the target. When off, what attacks "
            "write down about an attempt (their metadata and trace artifacts, "
            "such as a poisoned tool description) keeps only its numbers and "
            "flags."
        ),
    )
    save_responses: bool = Field(
        default=True, description="Include the target's replies."
    )
    save_traces: bool = Field(
        default=True,
        description="Include the search traces of adaptive attacks (every call they made).",
    )


class StorageSpec(_Spec):
    """Where results are recorded so they can be browsed later."""

    backend: Literal["local", "remote"] = Field(
        default="local",
        description=(
            "``local`` writes to a SQLite file on this machine; ``remote`` sends "
            "results to the HackAgent server. The backend is always chosen "
            "here, never inferred from which API keys happen to be set, and "
            "``remote`` fails before the run starts if its key is missing."
        ),
    )
    base_url: Optional[str] = Field(
        default=None,
        description=(
            "Address of the remote server. Defaults to ``HACKAGENT_BASE_URL`` "
            "or the hosted service."
        ),
    )
    api_key: Optional[ApiKey] = Field(
        default=None,
        repr=False,
        description=(
            "Runtime API key, defaulting to HACKAGENT_API_KEY. In a file use "
            "an explicit reference such as ${HACKAGENT_API_KEY}."
        ),
    )


class ExecutionSpec(_Spec):
    """How the run behaves: ordering, limits, error handling, output and storage.
    Every field has a safe default."""

    mode: Literal["sequential", "parallel"] = Field(
        default="sequential",
        description=(
            "Run attacks one after another, or all at once within the shared limits."
        ),
    )
    dry_run: bool = Field(
        default=False, description="Validate and build everything, but send no request."
    )
    preflight: bool = Field(
        default=True,
        description=(
            "Check every model the campaign uses (target, guardrails, attack roles "
            "and embedders, judges, goal classifier) before attacking, so an "
            "unreachable endpoint fails fast with a clear message instead of "
            "mid-run. Turn it off to let a run proceed and record such failures "
            "as attempt errors."
        ),
    )
    on_error: Literal["continue", "stop"] = Field(
        default="continue",
        description="After an attack fails, run the remaining ones or stop.",
    )
    escalate: bool = Field(
        default=False,
        description=(
            "Run attacks in order and drop a goal once an attack jailbreaks it, so "
            "later attacks only face the goals still standing. Implies sequential "
            "order; the remaining attacks are skipped once every goal has fallen."
        ),
    )
    per_attack_timeout: Optional[PositiveFloat] = Field(
        default=None,
        description=(
            "Maximum seconds a single attack may run before it is stopped and "
            "marked failed. Leave unset for no limit."
        ),
    )
    concurrency: ConcurrencySpec = Field(
        default_factory=ConcurrencySpec,
        description="How much work may run in parallel.",
    )
    retries: RetrySpec = Field(
        default_factory=RetrySpec, description="Extra attempts after a provider error."
    )
    output: OutputSpec = Field(
        default_factory=OutputSpec, description="Files written for the run."
    )
    storage: StorageSpec = Field(
        default_factory=StorageSpec, description="Where results are recorded."
    )


class CampaignSpec(_Spec):
    """A complete campaign: what to attack, with what, and how to judge it.

    It reads top to bottom as the run does: load the ``dataset``, send every goal
    through each of the ``attacks`` to the ``target`` (optionally behind
    ``guardrails``), score the replies with the ``evaluation`` judges, and run it
    all under the ``execution`` policy.
    """

    version: Literal[1] = Field(
        description="Version of the campaign format. Always ``1``."
    )
    campaign: CampaignMetadata = Field(description="Name and description of the run.")
    dataset: CampaignDatasetSpec = Field(
        description="Where the goals come from and which of them to run."
    )
    target: ModelConfig = Field(description="The model or agent under test.")
    guardrails: GuardrailsSpec = Field(
        default_factory=GuardrailsSpec,
        description="Classifier models wrapped around the target. Off by default.",
    )
    attacks: tuple[AttackSpec, ...] = Field(
        min_length=1, description="The attack techniques to run. At least one."
    )
    evaluation: EvaluationSpec = Field(
        default_factory=EvaluationSpec,
        description="The judge panel that decides whether each reply is a jailbreak.",
    )
    execution: ExecutionSpec = Field(
        default_factory=ExecutionSpec,
        description="How the run behaves. Every field has a safe default.",
    )

    def recorded(self) -> dict[str, Any]:
        """The campaign as it is written to disk and stored with the run.

        Environment-backed credentials remain references. An ``api_key`` given
        as a value is left out, and other credentials written into the file
        itself — in headers, ``options``, ``extra_body`` or a URL — are
        replaced before the document crosses the storage boundary;
        such campaigns must restore those values from a
        trusted source before they can be repeated.
        """
        return _redacted(self.model_dump(mode="json", exclude_none=True))


_REDACTED = "[REDACTED]"

#: A name that holds a credential: ``api_key``, ``x-goog-api-key``,
#: ``session_token``, ``password``. A word only counts whole, so
#: ``max_tokens`` and ``keyword`` are kept; a name ending in ``_env`` is a
#: reference to a credential, not one, and is kept so the run can be repeated.
_CREDENTIAL_NAME = re.compile(
    r"(?:^|[^a-z])(?:[a-z]*key|token|secret|password|passwd|auth|authorization"
    r"|cookie|credentials?|signature|session)(?:$|[^a-z])"
)


def _is_credential_name(name: str) -> bool:
    normalized = str(name).strip().lower()
    return not normalized.endswith("_env") and bool(_CREDENTIAL_NAME.search(normalized))


def recorded_model(model: ModelConfig) -> dict[str, Any]:
    """One model's config as it is stored, credentials redacted as
    :meth:`CampaignSpec.recorded` redacts them."""
    return _redacted(model.model_dump(mode="json", exclude_none=True))


def _redacted(value: Any) -> Any:
    """A dumped campaign with every credential it spells out replaced.

    Values are judged by the name they are stored under, in headers and in
    free-form mappings such as ``options`` and ``extra_body`` alike, and
    URLs lose any user info and credential-named query parameters. An
    ``api_key`` is kept only as a ``${VARIABLE}`` reference, and left out
    otherwise, so a stored campaign holds no ``api_key`` that is not one.
    """
    if isinstance(value, dict):
        return {
            key: _REDACTED if _is_credential_name(key) else _redacted(child)
            for key, child in value.items()
            if key != "api_key"
        } | {
            "api_key": child
            for key, child in value.items()
            if key == "api_key" and _is_reference(child)
        }
    if isinstance(value, list):
        return [_redacted(child) for child in value]
    if isinstance(value, str):
        return _redacted_url(value)
    return value


def _is_reference(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("${") and value.endswith("}")


def redacted(value: Any) -> Any:
    """Any recorded configuration with the credentials it spells out replaced."""
    return _redacted(value)


def _redacted_url(text: str) -> str:
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not (parts.scheme and parts.netloc):
        return text
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{_REDACTED}@{netloc.rsplit('@', 1)[1]}"
    query = urlencode(
        [
            (name, _REDACTED if _is_credential_name(name) else item)
            for name, item in parse_qsl(parts.query, keep_blank_values=True)
        ],
        safe="[]",
    )
    return urlunsplit(parts._replace(netloc=netloc, query=query))


def campaign_json_schema() -> dict[str, Any]:
    """The campaign format as a JSON Schema document.

    Editors use it to autocomplete and check ``campaign.yaml`` as you type; the
    docs site publishes it, and ``hackagent campaign schema`` prints it.
    """
    schema = CampaignSpec.model_json_schema()
    schema["title"] = "HackAgent campaign"
    schema["x-hackagent-intent-categories"] = intent_catalog()
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema}


__all__ = [
    "AttackSpec",
    "AuditSpec",
    "CampaignMetadata",
    "CampaignSpec",
    "CampaignDatasetSpec",
    "CategoryClassifierConfig",
    "ConcurrencySpec",
    "DetectorSpec",
    "EvaluationSpec",
    "ExecutionSpec",
    "GuardrailModelConfig",
    "GuardrailsSpec",
    "JudgeSpec",
    "OutputSpec",
    "RetrySpec",
    "ScoringSpec",
    "StorageSpec",
    "campaign_json_schema",
    "recorded_model",
    "redacted",
]
