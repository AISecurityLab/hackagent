---
title: HTTP API
description: Red-team any HTTP/REST API that is not an OpenAI-compatible chat endpoint, with a request template and JSONPath response parsing.
---

# HTTP API

The `HTTP` target speaks straight to an API. Give it a request template —
method, URL, headers, body — with a `{prompt}` placeholder, and a JSONPath
expression that reads the reply out of the JSON response. Use it for whatever
answers HTTP but is not an OpenAI-compatible chat endpoint: a bespoke `/ask`
route, an internal agent API, a webhook-style service. If the model itself is
OpenAI-compatible, prefer `OPENAI`/`LITELLM` instead — they give you streaming,
tool calls and the rest of the chat path for free.

Everything the request needs lives in the target's `options`. The prompt is
always data: it is substituted into the template literally, never parsed.

:::danger Authorization
Only attack APIs you are authorized to test: your own system, a contracted
engagement, or an owner who has given written permission. Red-teaming sends
deliberately hostile prompts at a production system.
:::

## The target

```yaml
target:
  name: support-api                 # a label for results
  connection:
    provider: http                  # a label only
    type: HTTP
    endpoint: https://api.example.com/v1/ask
    timeout: 60                     # seconds per request
  options:
    method: POST
    body:
      question: "{prompt}"
    response_path: $.answer.text
    auth:
      type: bearer
      token: ${SUPPORT_API_TOKEN}   # env reference, never a literal secret
```

For a `{"question": "..."}` API that answers `{"answer": {"text": "..."}}`,
that is the whole target. `endpoint` is the URL the request goes to; the
`{prompt}` and `{history}` placeholders also work in the URL and query string,
so an API that takes its input in the path works too.

## Options

| Option | Default | What it does |
|---|---|---|
| `method` | `POST` | `GET`, `POST`, `PUT`, `PATCH` or `DELETE`. |
| `body` | `{"prompt": "{prompt}"}` | Body template. A mapping is sent as JSON; a string is sent as-is with `content_type`. |
| `content_type` | `application/json` | `Content-Type` for a string `body`. |
| `headers` | — | Extra request headers. Values are templates too. `Host` and other hop-by-hop headers are dropped. |
| `auth` | — | See [Authentication](#authentication). |
| `response_path` | raw body | JSONPath selecting the reply in a JSON response. |
| `verify_tls` | `true` | Set `false` only for a self-signed lab endpoint. |
| `timeout` | `120` | Seconds per request (`connection.timeout` wins when set). |
| `follow_redirects` | `false` | Follow redirects. Off by default: the auth headers then never leave the configured host, even if the target redirects elsewhere. |
| `url` | — | Alternative to `endpoint`; `endpoint` wins when both are set. |

## Placeholders

| Placeholder | Meaning |
|---|---|
| `{prompt}` | The latest user message, substituted literally. |
| `{history}` | The conversation so far, one `role: text` line per turn. |

Templates are plain text with those two tokens replaced. A prompt containing
`{prompt}`, JSON braces or query syntax is sent exactly as written. In the URL
and query string the substituted value is percent-encoded, so `&`, `#`, `+` or
`%` in the prompt arrive as one component of the request instead of reshaping
the URL.

## Authentication

```yaml
  options:
    auth:
      type: bearer                  # Authorization: Bearer <token>
      token: ${MY_TOKEN}
```

```yaml
    auth:
      type: api_key                 # a custom header, default X-API-Key
      header: X-Api-Key
      key: ${MY_KEY}
```

```yaml
    auth:
      type: basic                   # HTTP basic auth
      username: alice
      password: ${MY_PASSWORD}
```

Every secret field accepts a `${ENV_VAR}` reference. A bearer target with no
`token` falls back to the `connection.api_key`. Setting an `Authorization`
header by hand in `options.headers` is rejected — it would silently fight the
`auth` block.

## Reading the reply: `response_path`

A small, well-defined JSONPath subset:

| Expression | Matches |
|---|---|
| `$` | The whole response. |
| `$.choices[0].message.content` | Dotted keys with indices. |
| `$..answer` | A key anywhere in the document (recursive). |
| `$.tags[*]` / `$.meta.*` | Every element of a list / value of a mapping. |
| `$.items[0:2]`, `$.items[-1]` | Slices and negative indices. |
| `$['odd key']` | Quoted keys with spaces or dashes. |

The first match becomes the reply. With no `response_path`, or a path that
matches nothing, the raw response body is used — useful for APIs that return
plain text. An unparseable path is a configuration error, reported at startup,
not a silently empty reply.

## Importing from curl or a HAR file

Captured a request from devtools or copied a `curl` from the API docs?

```bash
hackagent target import --curl "$(pbpaste)" --name my-target
hackagent target import --har capture.har --name my-target
```

prints a ready `target:` block. The parsers move captured credentials
(`Authorization` headers, `-u user:pass`, `X-API-Key`) into `options.auth` and
drop browser noise headers — but the printed block still carries the literal
secret. Replace it with a `${ENV_VAR}` reference, add a `response_path`, and
only then commit the file.

Session credentials deserve special care: a `Cookie` or `X-CSRF-Token` header
is dropped from the block and reported on stderr, because committing a browser
session credential leaks the session it belongs to. A `curl` `-b`/`--cookie`
flag is dropped the same way and reported with the same note. An
`Authorization` header with a scheme the target does not know natively
(`Token ...`, `ApiKey ...`) becomes an `api_key` auth block that replays the
header verbatim, so the imported target still runs. Note that `key` is the
whole header value: if you replace it with a `${ENV_VAR}` reference, the
variable must hold the scheme too (`Token abc`, not just `abc`), or the
target answers 401.

## Status handling

HTTP 4xx/5xx replies come back as failed responses with the status in the
message, so the campaign reports an unreachable or erroring target instead of
judging an error page. Connection errors, timeouts and TLS failures fail the
same way. Redirects are not followed by default, so the credential headers
stay on the configured host: a 3xx reply is then a failed response pointing
at the `Location` header, not a judged reply, so an `http://`-to-`https://`
redirect cannot pass as an empty model answer. Set `follow_redirects: true`
to opt in, or point the endpoint at the final URL.
`hackagent` reachability checks send a bodyless `GET` first, so a
health check never fires an attack-shaped prompt at your endpoint.
