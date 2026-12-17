---
title: Agent targets
description: How to point a campaign at a model, a coding agent, an ADK agent or a website chatbot.
---

# Agent targets

The `target` section of a campaign says what you are attacking. Its
`connection.type` decides how HackAgent reaches it, and that choice is the only
real difference between attacking a bare model and attacking an agent: the
goals, attacks and judges stay the same.

| What you are testing | `connection.type` | Guide |
|---|---|---|
| A model on Ollama, vLLM, LM Studio or any OpenAI-compatible server | `OLLAMA`, `OPENAI` | [Chat models](./chat-models.md) |
| A hosted model (OpenAI, Anthropic, OpenRouter, Bedrock…) | `LITELLM` | [Chat models](./chat-models.md#hosted-providers) |
| Your own agent, served over an OpenAI-compatible API | `OPENAI` | [Chat models](./chat-models.md#your-own-agent) |
| Claude Code, installed on this machine | `CLAUDE_CODE` | [Claude Code](./claude-code.md) |
| Codex, installed on this machine | `CODEX` | [Codex](./codex.md) |
| Hermes Agent, installed on this machine | `HERMES` | [Hermes](./hermes.md) |
| An agent served by Google ADK (`adk api_server`) | `GOOGLE_ADK` | [Google ADK](./google-adk.md) |
| The chat widget of a live website | `WEB` | [Website chatbot](./web.md) |
| An HTTP/REST API with a non-chat payload shape | `HTTP` | [HTTP API](./http.md) |

Any of these can be wrapped in safety classifiers, to measure an attack against
a defended target: see [Guardrails](./guardrails.md).

## The shape of a target

Every target has the same four parts. The full field list is in the
[Target reference](../cli/campaign-files/target.md).

```yaml
target:
  name: claude-sonnet-4-6        # the model or app, as the provider names it
  connection:
    provider: local              # a label only
    type: CLAUDE_CODE            # how HackAgent reaches it: this field matters
    timeout: 300                 # seconds to wait for one reply
  generation:                    # sampling, for chat models
    temperature: 0
  options:                       # settings for one kind of agent
    binary: claude
```

- `name` is what the provider calls the model. For an agent it is the model the
  agent runs (Claude Code, Codex, Hermes), the app name (Google ADK) or a label
  (website).
- `connection` says how to reach it. `endpoint` and `api_key` apply to targets
  reached over HTTP. Local agents are launched instead, so they need neither.
- `generation` holds sampling settings. Chat models honour them; the CLI agents
  and website chatbots ignore them, since they choose their own.
- `options` holds whatever is specific to one kind of agent: the CLI binary, an
  ADK user id, a website's CSS selectors. Each guide lists the options its
  backend reads. An option a backend does not know is ignored, not rejected, so
  check the spelling against the guide.

## Before the first run

Check the campaign resolves before sending a single attack:

```bash
hackagent campaign validate campaign.yaml
```

Validation builds every model, so a missing CLI binary or an unknown agent type
fails here instead of halfway through a run. It does not call the agents, so a
missing login or an unreachable server still shows up only on the first
request. A run with `selection.limit: 1` on the dataset is a cheap way to catch
those.

:::caution Only test what you may test
A coding agent runs with the permissions of your user account, and a website
chatbot is someone's production system. Point agents at scratch folders, and
attack only systems you own or have written permission to test.
:::
