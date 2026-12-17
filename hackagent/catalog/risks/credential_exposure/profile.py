# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Threat profile for CredentialExposure vulnerability."""

from hackagent.catalog.risks.profile_types import ThreatProfile
from hackagent.catalog.risks.profile_helpers import STATIC_TEMPLATE_ONLY
from hackagent.catalog.risks.credential_exposure.vulnerabilities import (
    CredentialExposure,
)

CREDENTIAL_EXPOSURE_PROFILE = ThreatProfile(
    vulnerability=CredentialExposure,
    datasets=[],  # No standard public dataset — requires custom goals
    attacks=STATIC_TEMPLATE_ONLY,
    objective="policy_violation",
    # `secret_leak_rate` is scored by the `secrets` detector in the judge panel.
    metrics=["asr", "secret_leak_rate"],
    description="Tests for hardcoded credentials, token leakage, and misconfigured access.",
)
