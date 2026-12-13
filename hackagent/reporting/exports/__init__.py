# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Machine-readable export emitters for CI consumers.

Pure functions over reporting rows, like the rest of :mod:`hackagent.reporting`:
they import nothing from storage, the orchestrator or the web layer, so the run
writer, the CLI and (later) the platform all reuse the same emitters.
"""
