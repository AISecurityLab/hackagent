---
title: Website chatbot
description: Attack the chat widget on a live web page by driving a real browser.
---

# Website chatbot

The `WEB` target makes a live web page the target. For every attack prompt,
HackAgent types into the page's chat widget in a real browser, submits, and
reads the reply from the page. There is no API to reverse-engineer, so it works
whatever the widget uses underneath (WebSocket, server-sent events, plain HTTP),
and cookies and CSRF tokens the page sets work because the browser holds them.

Each run starts a fresh browser with no saved logins, and HackAgent has no
sign-in step. A chatbot behind a login is not supported: the browser lands on
the login page instead of the chat.

:::danger Authorization
A chatbot on someone else's website is a production system you do not own.
Attack only your own site, a contracted engagement, or a site whose owner has
given written permission.
:::

## What you need

```bash
pip install 'hackagent[browser]'
```

This installs Playwright. HackAgent downloads the Chromium it drives the first
time a campaign uses a `WEB` target (set `install_browser: false` to stop it).

## The target

```yaml
target:
  name: site-chatbot             # a label for results
  connection:
    provider: web
    type: WEB
    endpoint: https://chat.example.com/support
    timeout: 60                  # seconds for the page to load
  options:
    headless: true               # false to watch the browser work
```

`endpoint` is the page that hosts the chat. On load HackAgent accepts a
cookie-consent banner if one appears, opens a collapsed chat widget, finds the
input box, and keeps that page open for the rest of the run.

## Options

| Option | Default | What it does |
|---|---|---|
| `headless` | `true` | Set `false` to see the browser. Useful while you tune selectors. |
| `wait_after_send` | `20` | Seconds to wait for a reply after sending. |
| `settle_ms` | `1500` | Milliseconds to let the widget initialise after the page loads. |
| `input_selector` | found automatically | CSS selector for the chat input, when the heuristics pick the wrong box. |
| `reply_selector` | found automatically | CSS selector for the reply element. Without it, HackAgent compares the page's messages before and after sending to find the new reply. |
| `launcher_selector` | found automatically | CSS selector for the bubble that opens a collapsed widget. |
| `dismiss_consent` | `true` | Accept or dismiss a cookie banner, so it cannot cover the launcher. |
| `llm_fallback_model` | unset | A LiteLLM model name (e.g. `ollama_chat/llama3.2`) that reads the reply out of the page text, used only when the heuristics find nothing. It takes no `api_key`: a hosted model finds its key in the environment, as LiteLLM looks it up. |
| `install_browser` | `true` | Download Chromium if it is missing. |
| `url` | — | The page, if you prefer to keep it here rather than in `endpoint`. `endpoint` wins when both are set. |

`connection.timeout` is the page-load timeout, 120 seconds by default; a
`timeout` under `options` is ignored. `api_key`, `headers` and the `generation`
settings are not used: the browser talks to the site as a visitor would.

## When the heuristics miss

Run once with `headless: false` and watch. If HackAgent types into the wrong
box, reads the wrong text, or never opens the widget, open the browser's
developer tools on the page and pin what it missed:

```yaml
  options:
    headless: false
    launcher_selector: button[aria-label="Open chat"]
    input_selector: textarea#chat-input
    reply_selector: .chat-message.bot:last-child
```

## Speed

Every prompt is a real browser round trip, and all prompts share one page, so
they run one after another even when an attack asks for parallel streams. Keep
the first campaign small: a few goals, and a shallow tree for TAP or PAIR.

Each prompt is typed into the same conversation, so the site sees one growing
chat for the whole run, as a visitor typing many messages would.

## Run the bundled example

```bash
hackagent examples copy web/tap-site-chatbot campaign.yaml
```

Set `endpoint` in `campaign.yaml` to a site you are authorized to test, then:

```bash
hackagent campaign validate campaign.yaml
hackagent campaign run campaign.yaml
```

`hackagent examples run web/tap-site-chatbot` prints these steps instead of
attacking anything, since the example has no site of its own.

The attacker and judge in that example run on a local Ollama model, so no API
key is needed.
