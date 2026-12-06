# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``hackagent mcp``: serve HackAgent's tools to MCP clients over stdio.

The server is :mod:`hackagent.interfaces.mcp_server`; this command only
starts it with the settings the root options resolved. It needs the
optional ``mcp`` extra, and says how to install it when it is missing.
"""

from __future__ import annotations

import click

from hackagent.interfaces.cli.utils import Failed, handle_errors


@click.command(name="mcp")
@click.pass_context
@handle_errors
def mcp(ctx: click.Context) -> None:
    """Serve HackAgent's tools to MCP clients over stdio.

    For coding agents and desktop apps. The client starts this command and
    talks to it on stdin and stdout: it lists and copies examples, validates
    campaigns, starts runs in the background and reads their results, as
    tools. API keys come from this process's environment, never from the
    client. Needs the mcp extra: pip install 'hackagent[mcp]'.

    \b
    Add it to a client as a stdio server whose command is:
      hackagent mcp
    """
    from hackagent.interfaces.mcp_server import MissingExtra, serve

    config = (ctx.find_root().obj or {}).get("config")
    try:
        serve(getattr(config, "settings", None))
    except MissingExtra as exc:
        raise Failed(str(exc)) from exc


__all__ = ["mcp"]
