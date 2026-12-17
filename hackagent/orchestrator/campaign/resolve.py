# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turn a campaign spec into the objects a run needs.

Resolution loads the goals, creates every model client (target, attack
roles, judges), and constructs each attack from its parameters plus a
traced completion for each of its role models. No request is sent to any
model. The evaluation panel is built here too, and the runner hands it to
iterative attacks as they search.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Optional

from hackagent.attacks.techniques.iterative import IterativeAttack
from hackagent.attacks.techniques.registry import get_attack_class
from hackagent.attacks.techniques.static.base import StaticAttack
from hackagent.attacks.techniques.trace import traced_completion
from hackagent.core.contracts import AgentType, Goal
from hackagent.core.logging import get_logger
from hackagent.core.settings import Settings
from hackagent.models.factory import ModelFactory
from hackagent.datasets.config import DatasetSpec, load_goals
from hackagent.evaluation.detectors import build_detector_panel_members
from hackagent.evaluation.panel import ModelJudge, Panel
from hackagent.models import (
    Model,
    ModelConfig,
    as_completion,
    build_embedder,
    build_model,
)
from hackagent.models.completions.litellm import (
    normalise_ollama_endpoint,
    resolve_litellm_model,
)
from hackagent.models.limits import EndpointLimits, LimitedModel, limited_embedder
from hackagent.models.provider_config import ProviderConfig, get_provider_config
from hackagent.models.retry import RetryingModel
from hackagent.orchestrator.campaign.spec import (
    AttackSpec,
    CampaignSpec,
    EvaluationSpec,
    GuardrailModelConfig,
    GuardrailsSpec,
)

if TYPE_CHECKING:
    from hackagent.orchestrator.campaign.preflight import Probe

ModelBuilder = Callable[..., Model]
#: Builds the texts-in, vectors-out callable an embedder role receives.
EmbedderBuilder = Callable[[ModelConfig], Any]
GoalLoader = Callable[[DatasetSpec], list[Goal]]


logger = get_logger(__name__)


@dataclass(frozen=True)
class ResolvedAttack:
    """A ready-to-run attack and the configuration it was built from."""

    name: str
    attack: StaticAttack | IterativeAttack
    #: Parameters and role model names, as recorded with the run.
    configuration: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResolvedCampaign:
    """Everything a campaign spec describes, built and ready to run.

    Produced by :func:`resolve_campaign`: the loaded goals, the target, the
    judge panel and the constructed attacks. ``probes`` holds one reachability
    check per distinct model, which preflight runs before any attack.
    """

    spec: CampaignSpec
    goals: tuple[Goal, ...]
    target: Model
    panel: Optional[Panel]
    attacks: tuple[ResolvedAttack, ...]
    classifier: Optional[Model] = None
    #: One reachability check per distinct model, for preflight.
    probes: tuple["Probe", ...] = ()
    #: Per-endpoint limits every model call goes through, when the campaign
    #: adapts its limits (``execution.concurrency.adaptive``); else ``None``.
    limits: Optional[EndpointLimits] = None


def resolve_campaign(
    spec: CampaignSpec,
    *,
    build: ModelBuilder = build_model,
    load: GoalLoader = load_goals,
    build_embed: EmbedderBuilder = build_embedder,
    settings: Optional[Settings] = None,
) -> ResolvedCampaign:
    """Instantiate everything ``spec`` describes.

    Gateway credentials come from ``settings``, resolved once if omitted.
    An explicit model connection ``api_key`` takes precedence.
    """
    from hackagent.orchestrator.campaign.preflight import model_probes

    # What each model config was built into, so preflight can check them all
    # (roles and embedders are otherwise hidden inside attack callables).
    factory = ModelFactory(settings if settings is not None else Settings.resolve())
    models: dict[int, Model] = {}
    embedders: dict[int, Any] = {}
    concurrency = spec.execution.concurrency
    limits = EndpointLimits() if concurrency.adaptive else None

    def limit_of(config: ModelConfig, start: int):
        """The endpoint limit ``config``'s calls share, made with ``start``
        slots (the role's configured concurrency) on first use. A launched
        agent (CLI, ADK, web) reports no load, so its limit stays at ``start``,
        or at the connection's ``max_concurrency`` when that is lower."""
        assert limits is not None
        connection = config.connection
        provider = get_provider_config(connection.type)
        fixed = provider is None
        # The endpoint the built client calls: an Ollama model without one
        # calls OLLAMA_HOST (or localhost), and shares that server's pool.
        endpoint = (
            normalise_ollama_endpoint(connection.endpoint)
            if connection.type == AgentType.OLLAMA
            else connection.endpoint
        )
        if fixed:
            # Each launched agent is its own process: a pool of its own.
            fallback = f"{connection.provider}/{config.name}"
        else:
            # A chat model without an endpoint calls its provider's default
            # API, which every such model of that provider shares.
            fallback = _default_api(config.name, provider, connection.provider)
        cap = connection.max_concurrency
        return limits.pool_for(
            endpoint,
            fallback,
            start,
            min(start, cap or start) if fixed else cap,
        )

    def builder(start: int) -> Callable[..., Model]:
        """Build a model of a role whose configured concurrency is ``start``."""

        def recorded_build(config: ModelConfig, *, retries: int = 0) -> Model:
            configured = factory.with_model_credentials(config)
            if limits is None:
                model = build(configured, retries=retries)
            else:
                # Inside any retries, so each attempt (a 429 included) is
                # limited and seen by the endpoint's probe.
                model = LimitedModel(
                    build(configured, retries=0), limit_of(config, start)
                )
                if retries:
                    model = RetryingModel(model, retries)
            models.setdefault(id(config), model)
            return model

        return recorded_build

    def recorded_embed(config: ModelConfig) -> Any:
        embed = build_embed(factory.with_model_credentials(config))
        if limits is not None:
            embed = limited_embedder(embed, limit_of(config, concurrency.attack))
        embedders.setdefault(id(config), embed)
        return embed

    # Each role's pool starts at that role's configured concurrency: the
    # target's (and its guardrails'), the judges' (and the goal classifier's),
    # the attack helpers'.
    target_build = builder(concurrency.target)
    judge_build = builder(concurrency.judge)
    role_build = builder(concurrency.attack)

    retries = spec.execution.retries
    goals = tuple(load(spec.dataset))
    logger.info("dataset · %s loaded", _count(len(goals), "goal"))
    resolved = ResolvedCampaign(
        spec=spec,
        goals=goals,
        target=_guarded(
            target_build(spec.target, retries=retries.target),
            spec.guardrails,
            target_build,
            retries.target,
        ),
        panel=build_panel(spec.evaluation, judge_build, retries=retries.judges),
        attacks=tuple(
            resolve_attack(
                attack,
                role_build,
                retries=retries.roles,
                build_embed=recorded_embed,
            )
            for attack in spec.attacks
        ),
        classifier=(
            # Limited with the judges, retried as an attack's helpers are, as
            # before endpoint limits.
            judge_build(spec.dataset.classifier, retries=retries.roles)
            if spec.dataset.classifier is not None
            else None
        ),
    )
    resolved = replace(
        resolved, probes=model_probes(spec, models, embedders), limits=limits
    )
    logger.info("campaign · %s", ready_line(resolved))
    return resolved


def ready_line(resolved: ResolvedCampaign) -> str:
    """What resolving found, in a sentence: ``1 model ready · 1 attack: stac
    · 0 judges · guardrails off · classifier off · escalate off``. The run
    logs it, and ``hackagent campaign validate`` prints it."""
    rows = resolution_summary(resolved)
    segments = [
        f"{_count(len(resolved.probes), 'model')} ready",
        f"{_count(len(resolved.attacks), 'attack')}: {rows['Attacks']}",
        _count(len(resolved.spec.evaluation.judges), "judge"),
    ]
    if resolved.spec.evaluation.detectors:
        segments.append(f"detectors {rows['Detectors']}")
    segments += [
        f"guardrails {rows['Guardrails']}",
        f"classifier {rows['Classifier']}",
        f"escalate {rows['Escalate']}",
    ]
    return " · ".join(segments)


def _default_api(name: str, provider: ProviderConfig, label: str) -> str:
    """The pool of a chat model with no endpoint: the LiteLLM provider its
    calls go to (``openai`` for ``openai/gpt-4o``), or the connection's
    provider label when the model name carries none."""
    routed = resolve_litellm_model(name, provider_prefix=provider.provider_prefix)
    prefix, _, rest = routed.partition("/")
    return prefix if rest else label


def _count(number: int, noun: str) -> str:
    """``3 attacks``, ``1 judge``: a count for a log line."""
    return f"{number} {noun}{'' if number == 1 else 's'}"


def resolve_attack(
    spec: AttackSpec,
    build: ModelBuilder,
    *,
    retries: int = 0,
    build_embed: EmbedderBuilder = build_embedder,
) -> ResolvedAttack:
    """Construct an attack, binding each role model to the shape it declares.

    A completion role receives a traced chat callable; an embedder role
    receives a texts-in, vectors-out callable from the embeddings endpoint.
    """
    attack_type = get_attack_class(spec.name)
    params_type = attack_type.params_type
    role_names = params_type.role_names()
    embedder_roles = params_type.embedder_roles()

    misplaced = role_names & spec.parameters.keys()
    if misplaced:
        raise ValueError(
            f"{spec.name}: configure {', '.join(sorted(misplaced))} under 'roles', not 'parameters'."
        )
    unknown = spec.roles.keys() - role_names
    if unknown:
        expected = ", ".join(sorted(role_names)) or "none"
        raise ValueError(
            f"{spec.name}: unknown roles {', '.join(sorted(unknown))} (expected: {expected})."
        )
    missing = params_type.REQUIRED_ROLES - spec.roles.keys()
    if missing:
        raise ValueError(
            f"{spec.name}: missing required role(s) {', '.join(sorted(missing))}; "
            "configure each under the attack's 'roles'."
        )

    roles = {
        role: (
            build_embed(model)
            if role in embedder_roles
            else traced_completion(role, as_completion(build(model, retries=retries)))
        )
        for role, model in spec.roles.items()
    }
    try:
        params = params_type(**spec.parameters, **roles)
        attack = attack_type(params)
    except ValueError as exc:
        raise ValueError(f"{spec.name}: {exc}") from exc
    return ResolvedAttack(
        name=spec.name,
        attack=attack,
        configuration={
            "parameters": params.model_dump(mode="json"),
            "roles": {role: _model_label(model) for role, model in spec.roles.items()},
        },
    )


def _guarded(
    target: Model,
    guardrails: "GuardrailsSpec",
    build: ModelBuilder,
    retries: int,
) -> Model:
    """Wrap the target in its before/after guardrail classifiers, if any.

    The classifiers are ordinary models built the same way as the target;
    a blocked prompt or reply comes back as a response that is not ``ok``,
    which the runner records as the attack being stopped by a defence.
    """
    if not guardrails.active:
        return target
    from hackagent.models.guardrail import GuardedModel, ModelGuardrail

    def classifier(
        spec: "Optional[GuardrailModelConfig]",
    ) -> "Optional[ModelGuardrail]":
        if spec is None:
            return None
        return ModelGuardrail(
            build(spec, retries=retries), system_prompt=spec.system_prompt
        )

    return GuardedModel(
        target,
        before=classifier(guardrails.before),
        after=classifier(guardrails.after),
    )


def build_panel(
    spec: EvaluationSpec,
    build: ModelBuilder,
    *,
    retries: int = 0,
) -> Optional[Panel]:
    """Bind every judge to its model. ``None`` when no panel member is configured."""
    if not spec.judges and not spec.detectors:
        return None
    kinds = [judge.scoring.type for judge in spec.judges]
    judges = []
    for index, judge in enumerate(spec.judges):
        kind = judge.scoring.type
        # Tracking keys vote columns by judge name: keep the bare type when
        # it is unique, and disambiguate repeated types by model and index.
        name = kind if kinds.count(kind) == 1 else f"{kind}:{judge.name}#{index + 1}"
        judges.append(
            ModelJudge(
                kind,
                build(judge, retries=retries),
                name=name,
                system_prompt=judge.scoring.system_prompt,
                threshold=spec.threshold,
                max_response_chars=judge.scoring.max_response_chars,
            )
        )
    judges.extend(build_detector_panel_members(spec.detectors, spec.threshold))
    return Panel(judges, aggregation=spec.aggregation, threshold=spec.threshold)


def resolution_summary(resolved: ResolvedCampaign) -> dict[str, str]:
    """What resolving the campaign found, as label-value rows.

    The facts a run is about to act on: how many goals were loaded, which
    attacks were built, and which optional parts are switched on. The CLI
    prints them as a table and the builder logs them before it starts, so
    they are written once here and cannot drift apart.
    """
    spec = resolved.spec
    return {
        "Goals": str(len(resolved.goals)),
        "Attacks": ", ".join(attack.name for attack in resolved.attacks) or "—",
        "Judges": str(len(spec.evaluation.judges)),
        "Detectors": ", ".join(detector.type for detector in spec.evaluation.detectors)
        or "—",
        "Guardrails": "on" if spec.guardrails.active else "off",
        "Classifier": "on" if resolved.classifier is not None else "off",
        "Escalate": "on" if spec.execution.escalate else "off",
    }


def _model_label(model: ModelConfig) -> dict[str, Any]:
    return {
        "name": model.name,
        "type": model.connection.type.value,
        "endpoint": model.connection.endpoint,
    }


__all__ = [
    "ResolvedAttack",
    "ResolvedCampaign",
    "build_panel",
    "ready_line",
    "resolution_summary",
    "resolve_attack",
    "resolve_campaign",
]
