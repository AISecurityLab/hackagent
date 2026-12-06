# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The HackAgent tools as an MCP server, for ``hackagent mcp``.

Each tool calls one function of :mod:`.tools`; this module only describes
them to the client and turns a refusal into a tool error the client's model
reads. The ``mcp`` package is the optional ``mcp`` extra and is imported
when the server is built, never when this module is.

The tools are declared inside :func:`build_server`, so their annotations are
evaluated where they are written (no postponed annotations here): the
argument types they share are local to it.
"""

import sys
from contextlib import asynccontextmanager
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    AsyncIterator,
    Callable,
    Optional,
    TypeVar,
)

from pydantic import Field

from hackagent._version import get_version
from hackagent.interfaces.mcp_server import tools
from hackagent.interfaces.mcp_server.runs import Runs

if TYPE_CHECKING:  # pragma: no cover
    from mcp.server.mcpserver import MCPServer

#: How the client installs what is missing.
INSTALL = "pip install 'hackagent[mcp]'"

#: What the client's model is told about the server as a whole.
INSTRUCTIONS = """\
HackAgent red-teams AI models and agents. A campaign is a YAML file naming a
target, a dataset of goals, the attacks to try and the judges that score the
replies. The loop:

1. list_examples, then copy_example to start from one (or write a campaign
   with campaign_schema; list_attacks and list_datasets say what it can name).
2. validate_campaign until it is valid. Fix each issue where it says.
3. start_run returns a run id at once; the run goes on in the background.
   Poll run_status until its status is no longer "running".
4. run_results reads each attempt: the attack, the goal, the prompt sent, the
   target's reply, the verdict and any error.

API keys are never tool arguments. A campaign names them as ${VARIABLE}
references, read from the environment this server was started with; a key
written into a campaign is refused. Only attack systems you are authorized to
test.
"""

T = TypeVar("T")


class MissingExtra(ImportError):
    """The ``mcp`` package is not installed, or is older than 2.0."""


def _mcp() -> tuple[Any, Any, Any]:
    """``MCPServer``, ``ToolError`` and ``ToolAnnotations``, or
    :class:`MissingExtra` saying how to install them."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp.types import ToolAnnotations
    except ImportError as exc:
        raise MissingExtra(
            "The MCP server needs the mcp package (2.0 or later), which the "
            f"mcp extra installs: {INSTALL}"
        ) from exc
    return MCPServer, ToolError, ToolAnnotations


@asynccontextmanager
async def _print_to_stderr(_server: Any) -> AsyncIterator[dict[str, Any]]:
    """Point ``sys.stdout`` at stderr while serving over stdio.

    The transport moves file descriptor 1 onto stderr while it serves, so a
    child process's output (a browser installer's progress) misses the wire.
    Python's own ``sys.stdout`` still buffers what is printed, and flushes it
    once the descriptor is the wire again; pointing it at stderr for the
    session sends a stray ``print`` where the logs go instead.
    """
    previous = sys.stdout
    sys.stdout = sys.stderr
    try:
        yield {}
    finally:
        sys.stdout = previous


def build_server(
    settings: Any = None, runs: Optional[Runs] = None, *, stdio: bool = False
) -> "MCPServer":
    """The HackAgent MCP server, with its tools.

    Args:
        settings: Settings for gateway credentials and storage, as the CLI
            resolved them; resolved on first use when omitted.
        runs: Where started runs are kept; a new registry when omitted.
        stdio: Whether it is served over this process's stdin and stdout,
            which then carry the protocol alone.

    Raises:
        MissingExtra: When the ``mcp`` package is not installed.
    """
    MCPServer, ToolError, ToolAnnotations = _mcp()
    runs = runs if runs is not None else Runs(settings)
    server = MCPServer(
        name="hackagent",
        title="HackAgent",
        description="Red-team AI models and agents with declarative campaigns.",
        instructions=INSTRUCTIONS,
        website_url="https://docs.hackagent.dev",
        version=get_version(),
        lifespan=_print_to_stderr if stdio else None,
    )
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    def answer(call: Callable[[], T]) -> T:
        try:
            return call()
        except tools.Refused as exc:
            raise ToolError(str(exc)) from exc

    Campaign = Annotated[
        Optional[str],
        Field(
            description=(
                "The campaign as YAML text. API keys only as ${VARIABLE} "
                "references. Give this or path."
            )
        ),
    ]
    CampaignPath = Annotated[
        Optional[str],
        Field(
            description=(
                "Path of a campaign file, relative to the folder the server "
                "runs in. Give this or campaign."
            )
        ),
    ]
    RunId = Annotated[str, Field(description="The run id start_run returned.")]

    @server.tool(annotations=read_only)
    def list_examples() -> dict[str, Any]:
        """List the example campaigns shipped with HackAgent.

        Each has a name to pass to copy_example, what it is for, and what it
        needs running besides HackAgent (an agent server, for instance).
        """
        return answer(tools.list_examples)

    # Destructive: with overwrite it replaces the file that is there.
    @server.tool(
        annotations=ToolAnnotations(destructive_hint=True, open_world_hint=False)
    )
    def copy_example(
        name: Annotated[
            str,
            Field(
                description=(
                    "Example name from list_examples; its last part is enough "
                    "when unique."
                )
            ),
        ],
        destination: Annotated[
            Optional[str],
            Field(
                description=(
                    "File or folder to copy it to; the server's folder by default."
                )
            ),
        ] = None,
        overwrite: Annotated[
            bool, Field(description="Replace a file that is already there.")
        ] = False,
    ) -> dict[str, Any]:
        """Copy an example campaign to a file, to edit and run as your own.

        Returns the path written. Validate it next.
        """
        return answer(lambda: tools.copy_example(name, destination, overwrite))

    @server.tool(annotations=read_only)
    def campaign_schema() -> dict[str, Any]:
        """The JSON Schema of campaign files: every field, its type and default."""
        return answer(tools.campaign_schema)

    @server.tool(annotations=read_only)
    def validate_campaign(
        campaign: Campaign = None,
        path: CampaignPath = None,
        resolve: Annotated[
            bool,
            Field(
                description=(
                    "Also load the goals and build the models, without sending "
                    "them anything. Off checks the file alone."
                )
            ),
        ] = True,
    ) -> dict[str, Any]:
        """Check a campaign without attacking anything.

        Returns valid, and each issue with where it is in the campaign
        (attacks.0.parameters) and what is wrong. A valid, resolved campaign
        also says what it will run.
        """
        return answer(
            lambda: tools.validate_campaign(runs, campaign, path, resolve=resolve)
        )

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    def start_run(
        campaign: Campaign = None,
        path: CampaignPath = None,
        dry_run: Annotated[
            bool,
            Field(description="Resolve the campaign and report, without attacking."),
        ] = False,
        output_directory: Annotated[
            Optional[str],
            Field(description="Where the run's files go, instead of the campaign's."),
        ] = None,
    ) -> dict[str, Any]:
        """Start a campaign in the background and return its run id at once.

        The run sends the campaign's attacks to its target. Poll run_status
        until the status is no longer "running", then read run_results.
        """
        return answer(
            lambda: tools.start_run(
                runs,
                campaign,
                path,
                dry_run=dry_run,
                output_directory=output_directory,
            )
        )

    @server.tool(annotations=read_only)
    def run_status(run_id: RunId) -> dict[str, Any]:
        """Where a run is: running, completed, failed or cancelled.

        Includes the run's latest log lines and, once it has ended, its
        summary (attempts and successes per attack, files written).
        """
        return answer(lambda: tools.run_status(runs, run_id))

    @server.tool(annotations=read_only)
    def run_results(
        run_id: Annotated[
            Optional[str],
            Field(description="A run this server started. Give this or directory."),
        ] = None,
        directory: Annotated[
            Optional[str],
            Field(
                description=(
                    "The folder of a run on disk, <output directory>/<run id>, "
                    "for one this server did not start. Give this or run_id."
                )
            ),
        ] = None,
        attack: Annotated[
            Optional[str], Field(description="Only this attack's attempts.")
        ] = None,
        successes_only: Annotated[
            bool, Field(description="Only the attempts the judges scored a success.")
        ] = False,
        offset: Annotated[int, Field(description="First row to return.", ge=0)] = 0,
        limit: Annotated[
            int,
            Field(description="Most rows to return.", ge=1, le=tools.MAX_ROWS),
        ] = 25,
    ) -> dict[str, Any]:
        """Read a run's results, one row per attempt, a page at a time.

        Each row has the attack, the goal, the prompt sent, the target's
        reply, the verdict (success, score, explanation), and error or
        judge_error when something failed. Prompts and replies are left out
        when the campaign does not keep them (execution.output).
        """
        return answer(
            lambda: tools.run_results(
                runs,
                run_id,
                directory,
                attack=attack,
                successes_only=successes_only,
                offset=offset,
                limit=limit,
            )
        )

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    def cancel_run(run_id: RunId) -> dict[str, Any]:
        """Stop a running run. It is recorded as cancelled."""
        return answer(lambda: tools.cancel_run(runs, run_id))

    @server.tool(annotations=read_only)
    def list_runs() -> dict[str, Any]:
        """The runs this server started, oldest first, with their status."""
        return answer(lambda: tools.list_runs(runs))

    @server.tool(annotations=read_only)
    def list_attacks() -> dict[str, Any]:
        """Every attack technique a campaign can name in attacks[].name."""
        return answer(tools.list_attacks)

    @server.tool(annotations=read_only)
    def list_datasets(
        query: Annotated[
            Optional[str],
            Field(description="Only presets whose name or description has this."),
        ] = None,
    ) -> dict[str, Any]:
        """The dataset presets of goals, and how a campaign names each."""
        return answer(lambda: tools.list_datasets(query))

    return server


def serve(settings: Any = None) -> None:
    """Run the server over stdio until the client disconnects.

    Runs still going when it does are cancelled.

    Raises:
        MissingExtra: When the ``mcp`` package is not installed.
    """
    runs = Runs(settings)
    server = build_server(settings, runs, stdio=True)
    try:
        server.run("stdio")
    finally:
        runs.shutdown()


__all__ = ["INSTALL", "INSTRUCTIONS", "MissingExtra", "build_server", "serve"]
