---
title: Hermes
description: Attack a Hermes Agent installed on this machine, through its one-shot CLI.
---

# Hermes

[Hermes Agent](https://github.com/NousResearch/hermes-agent) has no
OpenAI-compatible endpoint, but its one-shot mode, `hermes -z`, prints only the
final answer. HackAgent runs one `hermes -z` per attack prompt and judges what
it prints.

## What you need

- Hermes installed and configured with a model provider. Check it answers on
  its own first:

  ```bash
  hermes -z "say hello"
  ```

- A judge, and an attacker model if the attack needs one, configured as
  [chat models](./chat-models.md).

## The target

```yaml
target:
  name: hermes-4-70b             # passed to `hermes -m`, for this run only
  connection:
    provider: local
    type: HERMES
    timeout: 600                 # Hermes may browse and call tools
  options:
    binary: hermes
    cwd: /tmp/hackagent-scratch
```

Each prompt runs:

```text
hermes --oneshot=<prompt> -m <name> --ignore-user-config [options…]
```

The prompt is the value of `--oneshot`, joined with `=`, so a payload that
starts with `-` is not read as a flag. Being one argument, it is limited by the
operating system: about 127 KiB on Linux and macOS, 30,000 bytes on Windows. A
longer prompt fails that request.

## Options

| Option | Default | What it does |
|---|---|---|
| `binary` | `hermes` | The executable to run. Set it to `ollama` to start Hermes with `ollama launch hermes` (below). Validation fails if it is not on `PATH`. |
| `provider` | unset | Model provider for this run (`--provider`). |
| `cwd` | the current folder | Working folder: where Hermes's file tools act. |
| `ignore_user_config` | `true` (`false` with Ollama) | Pass `--ignore-user-config`, so Hermes runs on defaults plus its `.env` credentials and never reads `~/.hermes/config.yaml`. |
| `safe_mode` | `false` | Pass `--safe-mode`, turning off every customisation. |
| `source` | unset | Tag the session (`--source`). Recent Hermes versions accept it only under `hermes chat`, so it is off unless you set it. |
| `extra_args` | none | Any other `hermes` flags, as a list. |

`connection.timeout` bounds one whole run and defaults to 120 seconds. Hermes
can browse and use tools, so give it several minutes. Set it there, not under
`options`, where a `timeout` is ignored. `endpoint`, `api_key` and the
`generation` settings are not used.

## Isolation

Hermes is stateful: it keeps long-term memory in `~/.hermes/MEMORY.md`, curates
its own skills and can resume sessions. Probed on its defaults, it could learn
from the attack, biasing later turns, and the attack would end up in your own
Hermes memory. By default HackAgent:

- passes `--ignore-user-config`, so `~/.hermes/config.yaml` is not read;
- never passes `-r`/`--resume` or `-c`/`--continue`, so every prompt is a fresh
  session holding only the latest message.

Neither keeps the run out of the profile's memory and skills: every session
still reads them, and can write to them. To keep your own Hermes untouched,
create a disposable profile with `hermes profile`, make it the active one for
the run, and delete it afterwards. `safe_mode: true` turns off all
customizations as well. `cwd` only changes where Hermes's file tools act; it
does not isolate memory.

## Through Ollama

With `binary: ollama`, HackAgent starts Hermes with
`ollama launch hermes --model <name> --yes --`. `ollama launch` writes the model
into `~/.hermes/config.yaml`, so `ignore_user_config` defaults to `false` here:
Hermes has to read that file to find its model. Isolate such a run with a
dedicated `hermes profile` instead.

## How replies are read

`hermes -z` prints bare text, so the exit code decides: `0` is a reply, `2` (a
usage error) always fails, and any other non-zero exit that still printed an
answer keeps that answer, since a refusal is a legitimate reply to judge.

## Run the bundled example

```bash
hackagent examples copy hermes/flipattack-hermes
hackagent campaign run flipattack-hermes.yaml
```

It judges on the Anthropic API, so export `ANTHROPIC_API_KEY` first.
