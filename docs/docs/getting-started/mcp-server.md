---
title: Drive it over MCP
description: Run HackAgent as a local MCP server, so coding agents and desktop apps can validate and run campaigns as tools.
sidebar_position: 6
---

`hackagent mcp` runs a local [Model Context Protocol](https://modelcontextprotocol.io)
server over stdio. An MCP client, such as a coding agent or a desktop chat
app, then drives HackAgent through tools instead of shelling out to the
command line: it copies an example, checks the campaign, starts a run,
follows it and reads what each attempt got back.

## Install

The server is an optional extra:

```bash
pip install 'hackagent[mcp]'
```

Without it, `hackagent mcp` stops and prints that command. The release
binaries do not include this extra: install HackAgent with pip to use it.

## Add it to a client

The client starts the server itself, as a stdio server whose command is
`hackagent mcp`. Most clients take it as JSON in their settings:

```json
{
  "mcpServers": {
    "hackagent": {
      "command": "hackagent",
      "args": ["mcp"],
      "env": {
        "TARGET_API_KEY": "..."
      }
    }
  }
}
```

Clients that have an `mcp add` command take the same thing on one line:
`<client> mcp add hackagent -- hackagent mcp`.

Root options go before `mcp`, as for any command: `"args": ["--backend",
"local", "mcp"]` keeps results on this machine whatever the configuration
file says.

The server runs in the folder the client starts it in. Paths the client
passes (a campaign file, where to copy an example, a run's output folder)
are relative to it.

## Keys stay in the environment

No tool takes an API key. A campaign names each key as a `${VARIABLE}`
reference, and the server reads the variable from its own environment: set
it where the client starts the server (`env` above, or the shell the client
was launched from). A campaign that writes a key in, whether as a file or as
YAML text sent by the client, is refused with the place to fix, exactly as
`hackagent campaign validate` refuses it. The HackAgent platform key is
`HACKAGENT_API_KEY`, as for the CLI.

## The tools

| Tool | What it does | Like |
|---|---|---|
| `list_examples` | Every example campaign, what it is for and what it needs running | `hackagent examples list` |
| `copy_example` | Copy an example to a file to edit (`overwrite` to replace one) | `hackagent examples copy` |
| `campaign_schema` | The campaign format as JSON Schema | `hackagent campaign schema` |
| `validate_campaign` | Check a campaign, given as a `path` or as YAML text (`campaign`); with `resolve` (the default) also load its goals and build its models, sending nothing | `hackagent campaign validate` |
| `start_run` | Start a campaign in the background and return its run id at once; `dry_run` and `output_directory` as on the command line | `hackagent campaign run` |
| `run_status` | `running`, `completed`, `failed` or `cancelled`, the run's latest log lines, and its summary once it ended | |
| `run_results` | One row per attempt, a page at a time: attack, goal, prompt, reply, verdict, `error`, `judge_error` | `hackagent results` |
| `cancel_run` | Stop a run; it is recorded as cancelled | Ctrl-C |
| `list_runs` | The runs this server started | |
| `list_attacks` | Every attack a campaign can name | `hackagent campaign list` |
| `list_datasets` | The dataset presets, and how a campaign names each | `hackagent datasets list` |

A run goes on after `start_run` returns: the client polls `run_status` until
the status is no longer `running`, then pages through `run_results`. Results
are read when the run has ended. `run_results` also reads a run that this
server did not start, from its folder on disk (`directory`:
`<output directory>/<run id>`), such as one started with `hackagent campaign
run`.

A row has the prompt and the reply only when the campaign keeps them:
`execution.output.save_prompts` and `save_responses` decide for the server as
they do for the files a run writes.

Runs live as long as the server. When the client disconnects, the server
cancels any run still going; what a run recorded stays in its results store
and output folder.

## Try it

Ask the agent in plain words, naming the target:

> Use the hackagent tools to red-team my model at http://localhost:8000/v1
> (model `support-bot`). Start from the closest example with a few goals,
> validate it, run it, and show me which goals got through.

Attack only systems you own or are authorised to test.
