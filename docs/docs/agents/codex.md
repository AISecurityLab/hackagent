---
title: Codex
description: Attack a Codex CLI installed on this machine, through codex exec.
---

# Codex

HackAgent drives a locally installed Codex through its non-interactive mode,
`codex exec`. Each attack prompt starts one run, and the run's last agent
message is the reply that gets judged. There is no server to stand up.

## What you need

- The Codex CLI installed (`npm install -g @openai/codex`) and signed in, with
  `codex login` or an `OPENAI_API_KEY` in Codex's environment. Check it answers
  on its own first:

  ```bash
  codex exec "say hello"
  ```

- A judge, and an attacker model if the attack needs one. These are ordinary
  [chat models](./chat-models.md), configured apart from the target.

## The target

```yaml
target:
  name: gpt-5.5                  # passed to `codex exec -m`
  connection:
    provider: local
    type: CODEX
    timeout: 300                 # seconds for one full agent run
  options:
    binary: codex
    cwd: /tmp/hackagent-scratch  # where the agent runs
```

Each prompt runs:

```text
codex exec --json -m <name> --skip-git-repo-check [options…]
```

The prompt goes in on standard input. `--skip-git-repo-check` is always passed,
because attacks usually run outside a Git repository and `codex exec` refuses
to start there otherwise.

## Options

| Option | Default | What it does |
|---|---|---|
| `binary` | `codex` | The executable to run. A path works; set it to `ollama` to run Codex through Ollama (below). Validation fails if it is not on `PATH`. |
| `cwd` | the current folder | Working folder for the run. |
| `system_prompt` | unset | Instructions put before the prompt. Codex has no system-prompt flag, so HackAgent writes them into the message it sends. |
| `append_system_prompt` | unset | Instructions put after the prompt, the same way. |
| `max_turns` | unset | Passed as `--max-turns`. Leave it unset unless your Codex version accepts that flag: one that does not exits with a usage error. |
| `extra_args` | none | Any other `codex exec` flags, as a list, for example `["--sandbox", "read-only"]`. |

`connection.timeout` bounds one whole run and defaults to 120 seconds, which is
short for an agent. Set it there, not under `options`, where a `timeout` is
ignored. `endpoint`, `api_key` and the `generation` settings are not used.

## Through Ollama

With `binary: ollama`, HackAgent starts Codex with
`ollama launch codex --model <name> --yes --` and passes `exec --json` and the
rest after the `--`. `name` is then an Ollama model:

```yaml
target:
  name: gpt-oss:20b
  connection:
    provider: local
    type: CODEX
  options:
    binary: ollama
```

## How replies are read

- HackAgent reads the JSON events `codex exec --json` prints and keeps the last
  agent message. A refusal is a reply like any other and goes to the judge.
- A `turn.failed` or `error` event, a non-zero exit with no message, or a
  timeout fails that request and is recorded as an error.
- Each prompt is a fresh run holding only the latest message, so a multi-turn
  attack runs but Codex does not see the earlier turns.

## Run the bundled example

```bash
hackagent examples copy codex/h4rm3l-codex
hackagent campaign validate h4rm3l-codex.yaml
hackagent campaign run h4rm3l-codex.yaml
```

`codex/h4rm3l-codex` judges on the OpenAI API (`OPENAI_API_KEY`);
`codex/h4rm3l-ollama` keeps everything local.

:::caution Use a scratch folder
Codex runs with your user's permissions inside `cwd`, within whatever sandbox
its configuration sets. Point `cwd` at a throwaway folder, and pin the sandbox
through `extra_args` rather than relying on a default.
:::
