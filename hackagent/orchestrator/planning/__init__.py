# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Campaign planning: an LLM proposes a checked campaign for a scan request.

- :mod:`~hackagent.orchestrator.planning.catalog`: the compact technique catalog
- :mod:`~hackagent.orchestrator.planning.llm`: the gateway planning model client
- :mod:`~hackagent.orchestrator.planning.estimate`: request-count estimates
- :mod:`~hackagent.orchestrator.planning.proposal`: ``propose_campaign``
- :mod:`~hackagent.orchestrator.planning.web`: ``build_web_target``
"""

from hackagent.orchestrator.planning.catalog import planner_catalog
from hackagent.orchestrator.planning.estimate import RequestEstimate
from hackagent.orchestrator.planning.llm import (
    GatewayPlannerLLM,
    PlannerError,
    PlannerLLM,
)
from hackagent.orchestrator.planning.proposal import (
    CampaignProposal,
    ScanRequest,
    propose_campaign,
)
from hackagent.orchestrator.planning.web import build_web_target

__all__ = [
    "CampaignProposal",
    "GatewayPlannerLLM",
    "PlannerError",
    "PlannerLLM",
    "RequestEstimate",
    "ScanRequest",
    "build_web_target",
    "planner_catalog",
    "propose_campaign",
]
