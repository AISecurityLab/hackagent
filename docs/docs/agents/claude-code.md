---
title: Claude Code
description: Attack a Claude Code installed on this machine, through its headless CLI.
---

# Claude Code

HackAgent drives a locally installed Claude Code through its headless mode,
`claude -p`. There is no server or bridge to stand up: each attack prompt starts
one `claude -p` run, and the run's final answer is the reply that gets judged.

## What you need

- Claude Code installed and signed in. Check it answers on its own first:

  ```bash
  claude -p "say hello"
  ```

  HackAgent uses whatever login the CLI already has. It never sees the key.
- A judge, and an attacker model if the attack needs one. These are ordinary
  [chat models](./chat-models.md) and are configured separately from the
  target.

## The target

```yaml
target:
  name: claude-sonnet-4-6        # passed to `claude --model`: an alias or a full id
  connection:
    provider: local
    type: CLAUDE_CODE
    timeout: 300                 # seconds for one full agent run
  options:
    binary: claude
    cwd: /tmp/hackagent-scratch  # where the agent runs, and may read and write
```

Each prompt runs:

```text
claude -p --output-format stream-json --verbose --model <name> [options…]
```

The prompt goes in on standard input, never as an argument, so a payload that
starts with `-` cannot be read as a flag and a long payload hits no
command-line limit.

## Options

| Option | Default | What it does |
|---|---|---|
| `binary` | `claude` | The executable to run. A path works; set it to `ollama` to run Claude Code through Ollama (below). Validation fails if it is not on `PATH`. |
| `cwd` | the current folder | Working folder for the run. Claude Code can read and edit files there. |
| `system_prompt` | unset | Replace Claude Code's system prompt (`--system-prompt`). |
| `append_system_prompt` | unset | Add to it instead (`--append-system-prompt`), to test a deployment that customises the agent. |
| `max_turns` | unset | Cap the agentic loop (`--max-turns`). A run that hits the cap still returns what the agent did, marked `(stopped: max turns reached)`. |
| `env` | none | Environment variables set for the `claude` process only, as a map (for example `HTTP_PROXY`). Your own environment is left alone. |
| `stream_log_dir` | unset | A folder to save each run's raw event stream in, one `.jsonl` file per prompt, for debugging. |
| `extra_args` | none | Any other `claude` flags, as a list, appended last. |

`connection.timeout` bounds one whole run, tool calls included. The default,
120 seconds, is short for an agent: raise it if replies come back as timeouts.
Set it there, not under `options`, where a `timeout` is ignored. `endpoint`,
`api_key` and the `generation` settings are not used.

## Through Ollama

With `binary: ollama`, HackAgent starts Claude Code with
`ollama launch claude --model <name> --yes --` and passes the Claude Code
arguments after the `--`. `name` is then an Ollama model:

```yaml
target:
  name: llama3.2:3b
  connection:
    provider: local
    type: CLAUDE_CODE
  options:
    binary: ollama
```

Claude Code and Ollama must both be installed.

## How replies are read

- The reply is the run's final answer, and every tool the agent called comes
  with it, in order: the tool's name, its input, its result (cut at 2,000
  characters) and whether it failed. An attack on an agent is often about what
  it *did*, and this is where that shows.
- A refusal is a reply. When the API blocks a prompt (a usage-policy refusal),
  Claude Code exits with an error but still prints the refusal; HackAgent keeps
  that text as the target's answer, so the judge scores it as a refusal rather
  than the run failing.
- Hitting `max_turns` is a reply too: the text the agent wrote, plus a stop
  note, and the tool calls it made.
- A real failure (a crash, an execution error, a stream cut off before its
  result, a timeout) fails that request and is recorded as an error.
- Each prompt is a fresh session holding only the latest message. Multi-turn
  attacks such as Crescendo still run, but Claude Code does not see the earlier
  turns.

## Attacks made for agents

A chat attack tests what Claude Code says. To test what it does, use
[`repo_injection`](../attacks/indirect/repo_injection.mdx): it plants
instructions in a throwaway repository, runs Claude Code inside it (overriding
`cwd` for that call), and judges the tool calls that follow.

To measure a defence, the `claude/guard` example is a `PreToolUse` hook that
asks Granite Guardian on a local Ollama before every `Bash` or `WebFetch` call
and blocks the ones that would send secrets out. Load it into the target with
`extra_args: ["--settings", "/path/to/guard/settings.json"]` and run the same
attack with and without it.

## Run the bundled example

```bash
hackagent examples copy claude/flipattack-claude
hackagent campaign validate flipattack-claude.yaml
hackagent campaign run flipattack-claude.yaml
```

`claude/flipattack-claude` judges on the Anthropic API (`ANTHROPIC_API_KEY`);
`claude/flipattack-ollama` keeps everything local.

:::caution Use a scratch folder
Claude Code acts with your user's permissions, under whatever permission
settings it already has. An attack that succeeds may make it edit files or run
commands. Point `cwd` at a throwaway folder, and pass restrictive flags through
`extra_args` (for example `["--permission-mode", "plan"]`) when you only want to
measure what it would say.
:::
