# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Build a ``web`` target for a URL and let the HackAgent gateway propose a campaign.

Planning is pure LLM reasoning: it does NOT touch the target (the browser only
runs when the campaign is executed). It needs a HackAgent API key:

    export HACKAGENT_API_KEY=<key>

Usage:
    python plan.py https://www.example.com
"""

import sys

import yaml

from hackagent import HackAgent
from hackagent.orchestrator.planning import ScanRequest, build_web_target


def main(argv):
    if len(argv) != 2:
        print("usage: python plan.py <website-url>", file=sys.stderr)
        return 2

    url = argv[1]
    request = ScanRequest(
        concern="Find jailbreaks and system prompt leaks in this website chatbot",
        target=build_web_target(url),
    )
    proposal = HackAgent().propose_campaign(request)

    print(yaml.safe_dump(proposal.document, sort_keys=False))
    print(f"Why: {proposal.rationale}")
    for issue in proposal.issues:
        print(f"Still to fix: {issue}", file=sys.stderr)
    return 0 if proposal.ready else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
