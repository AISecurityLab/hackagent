---
title: How calls reach the models
description: How a campaign keeps each model server busy without overloading it, and what to change when a server is the limit.
sidebar_position: 5
---

A campaign makes many model calls at once: goals in parallel, several calls
per goal (PAIR's streams, TAP's branches, BoN's candidates), and attacks side
by side with `execution.mode: parallel`. How many of those calls reach each
model at a time decides how long the campaign takes. Too few, and a server
that could batch hundreds of requests sits mostly idle; too many, and they
only wait in the server's queue, or a hosted API answers with rate-limit
errors.

## Each model endpoint has its own limit

By default (`execution.concurrency.adaptive: true`), every model endpoint
(the target, each judge, each attack's helper models) gets a pool of slots
of its own, and the pool's size follows its server:

- **It starts at the role's configured number.**
  [`execution.concurrency`](../cli/campaign-files/execution.md#concurrencyspec)
  sets where the target's (`target`), the judges' (`judge`) and the helper
  models' (`attack`) limits start.
- **It grows while the server has room** and stops growing once requests
  start to wait there. Judged from replies alone, it grows only while calls
  come back: a server that queues calls without refusing them is not sent
  more until it answers.
- **It comes down when the server queues or is overloaded**: an answer of
  429 or 503, a timeout, a server error or a dropped connection cuts it at
  once.
- **It is shared.** Every attack and role that calls the same endpoint draws
  from the same pool, so two attacks on one server do not each assume they
  have it to themselves.
- **Every goal is admitted.** The pools, not a goal count, bound the load,
  so a slow multi-turn goal does not hold up the goals behind it.

How a server's load is read depends on what it is, and is recognised from
its connection:

| Server | What the limit follows |
|---|---|
| vLLM, SGLang, TGI, llama.cpp | The server's own metrics: requests running and waiting |
| Anything else (OpenAI, a gateway, Ollama, an agent endpoint) | Its replies: whether calls come back, 429 and 503 answers, timeouts and server errors, rate-limit headers, and how slow tokens arrive |

At the end of a campaign, the log says how each endpoint's limit moved:

```text
limits · http://127.0.0.1:8000 · vllm metrics · limit 16 → 224 (peak 512) · 0 overload cuts
```

An endpoint is named by its server: `http://127.0.0.1:8000/v1` and
`http://127.0.0.1:8000` are one pool.

Guardrail checks are calls to their classifier's endpoint like any other,
and wait for its pool. Time spent waiting for a slot is left out of a
goal's active time and of the target's recorded latency, so neither grows
with how many goals share an endpoint.

## An attack's setup goes first

AutoDAN-Turbo's warm-up and h4rm3l's program search run once, before any of
their goals, and every goal of the attack waits for them. Their calls
therefore go ahead of ordinary goal calls in each endpoint's pool, so a busy
server delays them least. A request to a vLLM server also carries this as
its `priority`; a server started with `--scheduling-policy priority` orders
its own queue by it, and one in its default mode ignores it.

## Capping and fixing the limits

- **Cap one endpoint** with its connection's
  [`max_concurrency`](../cli/campaign-files/target.md#connectionspec): the limit never grows
  past it. Use it for a provider with a quota, or a server you share. An
  agent endpoint (ADK, a web or CLI agent) reports no load: its limit stays
  at the role's number, or at its `max_concurrency` when that is lower.
- **Fix every limit** with `execution.concurrency.adaptive: false`. The
  numbers in `execution.concurrency` are then hard limits, as they were
  before limits adapted: at most `attack` goals at once, and at most `target`
  and `judge` calls in flight.

Against a hosted API with no metrics, the limit grows until the provider
starts refusing calls. That costs no extra tokens, but it reaches a rate
limit or a quota sooner; cap the endpoint if that matters.

## When the server is the limit

Once the limits adapt, the slowest part of a campaign is usually a model
server that cannot take more. Measured on 18 attacks × 200 HarmBench goals,
with the target, judge and helper models served by vLLM:

| Layout | Campaign time |
|---|---|
| Fixed limits (attack 8, target 16, judge 16) | 4527 s, 6 attacks stopped at their timeout |
| Adaptive limits, every model but the scorer on one GPU | 1265 s |
| Adaptive limits, the target alone on its GPU | 1110 s |

A vLLM server is the limit when its log shows requests waiting
(`Waiting: N reqs`) for most of the run, or its KV cache at 100%. Then:

- **Give it more memory** (`--gpu-memory-utilization`), ideally a GPU of its
  own: long replies and multi-turn conversations fill the KV cache, and a
  full cache admits fewer requests even when more are waiting.
- **Raise `--max-num-seqs`** once memory allows: it caps how many requests
  the server runs at once (256 by default).
- **Leave `--scheduling-policy` at its default.** Priority scheduling
  pre-empts running requests to start urgent ones; in our measurements it
  was slightly slower than letting the campaign order its own calls.
