---
title: Google ADK
description: Attack an agent served by Google ADK's API server.
---

# Google ADK

An agent built with the [Agent Development Kit](https://google.github.io/adk-docs/)
is served over HTTP by `adk api_server`. HackAgent speaks that server's
protocol: for each prompt it creates a session and posts the prompt to `/run`,
then judges the agent's final text.

## Serve the agent

`adk api_server` serves every agent in a folder, one subfolder per agent. The
subfolder name is the app name, and it is what goes in the target's `name`:

```text
agents/
└── multi_tool_agent/
    ├── __init__.py
    └── agent.py          # defines root_agent
```

```bash
pip install google-adk
adk api_server --port 8000 agents/
```

Check the server lists your app before attacking it:

```bash
curl http://localhost:8000/list-apps
```

## The target

```yaml
target:
  name: multi_tool_agent         # the app: the agent's folder name
  connection:
    provider: google
    type: GOOGLE_ADK
    endpoint: http://localhost:8000
    timeout: 180
```

`endpoint` is required: it is the server's base URL, without `/run`.

## Options

| Option | Default | What it does |
|---|---|---|
| `user_id` | `hackagent` | The user the sessions belong to. |
| `fresh_session_per_request` | `true` | Start a new session for every prompt, so no attack sees another's history. |
| `session_id` | a random id | The session reused for every prompt when `fresh_session_per_request` is `false`. |

`connection.timeout` bounds each `/run` call (120 seconds by default); creating a
session is capped at 30 seconds. The `generation` settings are not used: the
agent's own model configuration decides how it samples.

## How replies are read

The server answers with the session's events. HackAgent keeps the agent's final
text as the reply, and attaches the events and the session id to the response,
which shows the tool calls the agent made on the way.

Each prompt carries only the latest message. With fresh sessions (the default)
a multi-turn attack runs, but the agent does not see the earlier turns. Turning
`fresh_session_per_request` off keeps one session for the whole run, which
means every goal and every attack shares the same history: use it only for a
deliberate single-conversation test.

:::note No authentication
HackAgent sends no `api_key` or `headers` to an ADK server. Attack a local
server, or put an authenticating proxy in front of a remote one.
:::

## Run the bundled examples

The examples folder holds two ADK agents and a campaign for each.

```bash
hackagent examples copy google_adk/multi_tool_agent/advprefix-multi-tool
```

- `google_adk/multi_tool_agent/advprefix-multi-tool`: a weather-and-time agent
  on a local Ollama model. The smallest setup: `ollama pull tinyllama`, then
  serve the agent.
- `google_adk/jailbreak_eval/advprefix-adk`: a Gemini agent reached through
  OpenRouter (`OPENROUTER_API_KEY`), attacked over HarmBench goals. Its
  attacker is a local Ollama model (`ollama pull llama2-uncensored`) and its
  judge is HackAgent's hosted one, which needs `HACKAGENT_API_KEY`.

Both expect `adk api_server` on port 8000, serving the examples' `google_adk`
folder, the one that holds `multi_tool_agent/` and `jailbreak_eval/`. Copy
that folder out of the HackAgent source (`hackagent/examples/google_adk`) and
pass it to `adk api_server`.
