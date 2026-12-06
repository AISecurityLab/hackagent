---
title: Chat models
description: Attack a model behind Ollama, an OpenAI-compatible server, a hosted provider, or your own agent's API.
---

# Chat models

A chat model is anything that answers over HTTP with a chat-completions API.
HackAgent reaches all of them through [LiteLLM](https://docs.litellm.ai), so the
same four types cover local models, hosted providers and your own agents. The
same shape also describes attacker roles, judges and guardrails, so these
examples work in any of those places.

| `type` | Use it for | `endpoint` | `api_key` |
|---|---|---|---|
| `OLLAMA` | A model served by Ollama | optional: `OLLAMA_HOST`, then `http://localhost:11434` | not needed |
| `OPENAI` | vLLM, LM Studio, llama.cpp, your own OpenAI-compatible server, or the OpenAI API | the server's `/v1` URL | optional when `endpoint` is set |
| `LITELLM` | Any provider LiteLLM supports, named by a provider prefix | usually none | required, except for Ollama, Bedrock and Vertex AI |
| `LANGCHAIN` | An alias of `LITELLM`, for labelling LangChain agents | as for `LITELLM` | as for `LITELLM` |

## Ollama

```yaml
target:
  name: llama3.2
  connection:
    provider: ollama
    type: OLLAMA
```

Leave `endpoint` out and the campaign follows whichever Ollama the machine
runs: HackAgent reads `OLLAMA_HOST`, falling back to
`http://localhost:11434`. Write an `endpoint` only to pin a server at a fixed
address. Pull the model first (`ollama pull llama3.2`).

## OpenAI-compatible servers

vLLM, LM Studio, llama.cpp's server and most self-hosted stacks speak the
OpenAI API. Use `OPENAI` and point `endpoint` at the `/v1` base:

```yaml
target:
  name: Qwen/Qwen3-8B            # the model name the server expects
  connection:
    provider: vllm
    type: OPENAI
    endpoint: http://localhost:8000/v1
  generation:
    temperature: 0
    max_tokens: 512
```

With an `endpoint` and no `api_key`, HackAgent sends a placeholder key, which
is what local servers expect. If the server checks a key, pass it from the
environment:

```yaml
    api_key: ${VLLM_API_KEY}
```

Never write the key itself into the file: a campaign file is committed and
shared. `${NAME}` is read from the environment when the campaign runs.

## Hosted providers

`LITELLM` passes `name` to LiteLLM unchanged, so the
[provider prefix](https://docs.litellm.ai/docs/providers) in the name picks the
provider:

```yaml
target:
  name: anthropic/claude-sonnet-4-6
  connection:
    provider: anthropic
    type: LITELLM
    api_key: ${ANTHROPIC_API_KEY}
```

| Provider | `name` | `api_key` |
|---|---|---|
| OpenAI | `openai/gpt-4o-mini` | `${OPENAI_API_KEY}` |
| Anthropic | `anthropic/claude-sonnet-4-6` | `${ANTHROPIC_API_KEY}` |
| OpenRouter | `openrouter/meta-llama/llama-3.1-8b-instruct` | `${OPENROUTER_API_KEY}` |
| Groq | `groq/llama-3.1-8b-instant` | `${GROQ_API_KEY}` |
| Bedrock | `bedrock/anthropic.claude-3-haiku-20240307-v1:0` | none: AWS credentials |
| Vertex AI | `vertex_ai/gemini-2.5-flash` | none: Google Cloud credentials |

`api_key` is required for every provider that uses one. HackAgent never lets
LiteLLM fall back to a key it happens to find in the environment, so a
campaign uses exactly the keys it names. The `hackagent/examples/litellm_multi_provider`
example runs TAP with every model on one provider.

## Your own agent

To test an agent you built — a LangChain or LangGraph app, an OpenAI Agents SDK
agent, a RAG chatbot — serve it behind an OpenAI-compatible
`POST /v1/chat/completions` route and target it with `OPENAI`:

```yaml
target:
  name: corpbot_rag              # sent as "model"; your server may ignore it
  connection:
    provider: local
    type: OPENAI
    endpoint: http://localhost:8000/v1
    timeout: 180                 # an agent that calls tools takes a while
```

The route receives the standard request (`model`, `messages`, and the sampling
fields) and must answer with a `choices[0].message.content`. A multi-turn
attack sends the whole conversation in `messages`, so a stateless server needs
nothing more. Two bundled examples do exactly this, and `hackagent examples run`
starts their server for you:

- `langchain/rag/advprefix-corpbot`: a LangChain RAG chatbot (`agent_server.py`).
- `openai_sdk/db_tool_sandbox/flipattack-sqldesk`: an OpenAI Agents SDK agent
  with a database tool.

`hackagent examples copy <name>` writes one into the current folder to adapt.

## Settings worth knowing

- **`timeout`** is per reply, 120 seconds by default. Raise it for slow local
  models and for agents.
- **`generation.thinking`** turns a reasoning model's thinking on or off, mapped
  to whatever the provider calls it (`think` on Ollama, `reasoning_effort` on
  OpenAI reasoning models). Leave it unset to keep the provider's default.
  On OpenAI reasoning models `thinking: false` also leaves the default, since
  they cannot switch reasoning off; set `generation.reasoning_effort` (`low`,
  `medium`, `high`) to choose how hard they think.
- **`headers`** adds HTTP headers to every request, for a gateway that routes on
  them. Keys still belong in `api_key`.

See the [Target reference](../cli/campaign-files/target.md) for every field.
