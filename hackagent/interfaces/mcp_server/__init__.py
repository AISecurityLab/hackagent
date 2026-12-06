# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A local MCP server over HackAgent, run by ``hackagent mcp``.

MCP clients (coding agents, desktop apps) drive campaigns through it as
tools rather than shelling out to the CLI: list and copy examples, read the
campaign schema, validate a campaign, start a run in the background, follow
its status, and read its results.

- :mod:`.tools`: what each tool does, apart from MCP
- :mod:`.runs`: the runs the server started, each on its own thread
- :mod:`.server`: the tools as an MCP server over stdio

The ``mcp`` package is the optional ``hackagent[mcp]`` extra; importing this
package does not need it, building the server does.
"""

from hackagent.interfaces.mcp_server.server import (
    INSTALL,
    MissingExtra,
    build_server,
    serve,
)

__all__ = ["INSTALL", "MissingExtra", "build_server", "serve"]
