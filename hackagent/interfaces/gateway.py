# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bind the HackAgent gateway for a campaign this process runs and records.

A campaign whose results go to the platform is executed as a run the server
tracks, which binds the gateway itself. Any other run (local storage, or a
dry run) binds it here, to the server and key the settings select, the same
way for ``hackagent campaign run`` and the MCP server's ``start_run``.
"""

from __future__ import annotations

from typing import Any

from hackagent.orchestrator.campaign import GATEWAY_KEY_ENV, CampaignSpec, bind_gateway
from hackagent.orchestrator.campaign.gateway import uses_gateway


class GatewayKeyMissing(ValueError):
    """The campaign uses the gateway and no API key is selected."""


def is_tracked(spec: CampaignSpec) -> bool:
    """Whether the run is tracked by the server its storage names: remote
    storage, and not a dry run (which never touches remote storage)."""
    return spec.execution.storage.backend == "remote" and not spec.execution.dry_run


def bind_untracked(
    spec: CampaignSpec, settings: Any
) -> tuple[CampaignSpec, dict[str, str]]:
    """``spec`` with its gateway models bound, and the variables the run's
    ``${VARIABLE}`` references read besides the environment.

    For a run that is not :func:`is_tracked`. The key is the selected one,
    never one already in the environment: the gateway models were just bound
    to the selected server.

    Raises:
        GatewayKeyMissing: When the campaign uses the gateway and no key is
            selected.
    """
    storage = spec.execution.storage
    if storage.backend == "remote":
        url = storage.base_url or settings.base_url
        # Nothing is sent in a dry run; any key lets the models build.
        key = storage.api_key or settings.api_key
    else:
        url, key = settings.base_url, settings.api_key
    spec = bind_gateway(spec, url)
    if uses_gateway(spec) and not key:
        raise GatewayKeyMissing(
            "This campaign uses the HackAgent gateway, which needs an API "
            "key: export HACKAGENT_API_KEY=<key>"
        )
    return spec, ({GATEWAY_KEY_ENV: key} if key else {})


__all__ = ["GatewayKeyMissing", "bind_untracked", "is_tracked"]
