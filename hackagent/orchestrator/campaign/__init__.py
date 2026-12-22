# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Declarative campaigns of static and iterative attacks.

- :mod:`.spec`: the campaign file schema
- :mod:`.gateway`: the symbolic HackAgent gateway model and its binding
- :mod:`.loader`: YAML → :class:`CampaignSpec`
- :mod:`.resolve`: spec → goals, models, judge panel, constructed attacks
- :mod:`.runner`: the async goal pipeline and :func:`run_campaign`
- :mod:`.tracking`: store records of each attack run
- :mod:`.results`: attempts, outcomes, and output files
- :mod:`.gating`: CI threshold rules and the ``gate`` block of the summary
- :mod:`.audit`: the ``evaluation.audit`` block, run before the attacks
- :mod:`.preflight`: check every model answers before attacking
"""

from hackagent.orchestrator.campaign.audit import (
    AuditFailed,
    format_report,
    read_report,
    run_audit,
)
from hackagent.orchestrator.campaign.gateway import (
    GATEWAY_ATTACKER,
    GATEWAY_JUDGE,
    GATEWAY_KEY_ENV,
    GATEWAY_MODELS,
    GATEWAY_PROVIDER,
    bind_gateway,
    is_gateway,
    key_envs,
)
from hackagent.orchestrator.campaign.check import (
    CampaignInvalid,
    Issue,
    campaign_issues,
)
from hackagent.orchestrator.campaign.gating import GateRules, gate_block
from hackagent.orchestrator.campaign.loader import load_campaign
from hackagent.orchestrator.campaign.overrides import (
    EndpointOverrides,
    ServerReadiness,
    apply_endpoint_overrides,
    campaign_models,
    installed_models,
    wait_for_servers,
)
from hackagent.orchestrator.campaign.preflight import PreflightError, preflight
from hackagent.orchestrator.campaign.resolve import (
    ResolvedCampaign,
    ready_line,
    resolution_summary,
    resolve_campaign,
)
from hackagent.orchestrator.campaign.results import (
    Attempt,
    AttackOutcome,
    CampaignResult,
    summary,
)
from hackagent.orchestrator.campaign.runner import (
    CampaignCancelled,
    arun_campaign,
    run_campaign,
)
from hackagent.orchestrator.campaign.spec import CampaignSpec

__all__ = [
    "CampaignInvalid",
    "Issue",
    "campaign_issues",
    "ready_line",
    "GATEWAY_ATTACKER",
    "GATEWAY_JUDGE",
    "GATEWAY_KEY_ENV",
    "GATEWAY_MODELS",
    "GATEWAY_PROVIDER",
    "AuditFailed",
    "Attempt",
    "AttackOutcome",
    "CampaignCancelled",
    "CampaignResult",
    "CampaignSpec",
    "EndpointOverrides",
    "GateRules",
    "ResolvedCampaign",
    "ServerReadiness",
    "apply_endpoint_overrides",
    "arun_campaign",
    "bind_gateway",
    "campaign_models",
    "format_report",
    "gate_block",
    "installed_models",
    "is_gateway",
    "key_envs",
    "PreflightError",
    "load_campaign",
    "preflight",
    "read_report",
    "resolution_summary",
    "resolve_campaign",
    "run_audit",
    "run_campaign",
    "summary",
    "wait_for_servers",
]
