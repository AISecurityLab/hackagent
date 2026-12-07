# `hackagent scan` and the campaign planner — design

Status: draft for approval · 2026-12-07

## Intent

Setting up a target and a campaign is the hardest part of HackAgent for a
new user: the reference `campaign.yaml` is ~350 lines, each attack needs its
own helper roles (TAP: attacker + on_topic; RAG: attacker + embedder;
AutoDAN-Turbo: three), judges need a scoring type, and the dashboard's agent
form asks for type, provider, endpoint, auth, headers and limits. Users know
*what* they want to test ("my support bot at this URL, for prompt
injection"), not which of these knobs gets them there.

We add a **planner**: an LLM that turns a short description of the target
and the concern into a complete, checked campaign, which the user reviews
before anything is attacked. It is reached three ways:

- **CLI:** `hackagent scan`, the one new command.
- **TUI and dashboard:** a prompt with a short call to action ("Let's hack.
  What are we testing?"). The word *planner* does not appear in either UI.
- **Code:** `hackagent.orchestrator.planning` (the module already exists).

"Planner" is the internal name only: module, docs for contributors, logs.

## History this builds on

`hackagent scan <url>` existed until the campaign migration (`8c7b7fcb`,
9 Oct 2026; CLI removal in `51e89b2a`, 11 Oct 2026). It red-teamed a website
chatbot through a real browser and, with `--plan`, asked an LLM to pick the
attack. The browser target survived as `connection.type: WEB` (see
`hackagent/examples/web/tap-site-chatbot.yaml`); the planner survived in
`hackagent/orchestrator/planning/` but still emits the pre-campaign
`{"attack_type": …, "goals": …}` dict and only knows web chatbots. The old
command's source is at `git show 8c7b7fcb^:hackagent/interfaces/cli/commands/scan/command.py`.

The new `scan` restores the website-chatbot use (`hackagent scan <url>`)
and generalises it to any target, on top of campaigns.

## Goals

1. `hackagent scan` takes a target and a plain-language concern and produces
   a campaign document that passes `campaign_issues()` with no issues.
2. It shows what it will do — target, goals source and count, attacks with
   their roles, judges, and an estimated number of target requests — and
   asks before attacking. A "yes" runs it exactly as `hackagent campaign run`
   would; the campaign file is always saved so the run is reproducible.
3. The planner runs on **`hackagent/attacker-v1`**, the attacker model the
   HackAgent API serves through its LLM gateway. No new gateway model.
4. The same planning core serves the TUI and the dashboard.

## Non-goals

- A free-form chat. The planner returns a proposal; the user accepts,
  edits, or asks again with a different description.
- Choosing or creating secrets. The planner never sees or writes an API key.
- A new gateway model, usage role or pricing (`hackagent/planner-v1` was
  considered and dropped, see Approaches).
- Local-model planning (the old `--planner-model`).
- Probing the target during planning. Planning is pure reasoning over the
  description; the existing preflight checks reachability before a run.

## Anti-goals (failure even if it "works")

- Attacking without an explicit yes, or from a non-interactive shell without
  `--yes`.
- Writing an API key into a campaign file, or sending one to the gateway.
- Saving a campaign that `campaign_issues()` rejects, or inventing attack or
  parameter names.
- Showing the user the upstream model behind the gateway, or the word
  "planner" in the TUI/dashboard.

## Constraints (from the code as it is)

- **Gateway** (`hackagent-api/src/api/generate/`): OpenAI chat-completions
  format at `{base_url}/v1/chat/completions`; auth by API key, dashboard
  sign-in, or run token; **no streaming**; input capped by
  `ATTACKER_MAX_INPUT_TOKENS` (default 32k), output by
  `ATTACKER_MAX_OUTPUT_TOKENS` (4096); `tools`, `tool_choice` and
  `response_format` are forwarded but the upstream model varies per
  deployment (OpenRouter-hosted; self-hosted example: Qwen2.5-7B-Instruct),
  so neither tool calling nor JSON mode can be relied on. Calls are billed
  to the organization's credits and logged with usage role `generator`.
- **Account required.** With no `HACKAGENT_API_KEY` (CLI/TUI) or sign-in
  (dashboard) the planner cannot run. `hackagent web` in local mode only has
  it if the user has a key configured.
- **Validation** is `hackagent.orchestrator.campaign.check.campaign_issues()`:
  each issue has a document path (`attacks.0.parameters`) and a sentence.
- **Running** a campaign from the CLI with gateway models is already handled
  by `hackagent campaign run` (`interfaces/cli/commands/campaign.py`,
  `bind_gateway`, `run_environment`, `execute_spec`/`run_campaign`).
- **Gateway models inside campaigns** are written
  `{name: hackagent/attacker-v1 | hackagent/judge-v1, connection: {provider: hackagent, type: OPENAI}}`
  with no endpoint or key (`orchestrator/campaign/gateway.py`).

## Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| Model | `hackagent/attacker-v1` as is | Zero new infra; quality and tool support vary by deployment; usage shows as `generator` | **Chosen** (user) |
| | New `hackagent/planner-v1` falling back to the attacker | Separate billing/quality knob; API change | Dropped |
| | Local LiteLLM model (old default) | Works offline, but its campaigns still need the gateway to run | Dropped |
| Loop | Plain JSON reply, validated locally, issues fed back for repair | Works on any upstream model | **Chosen** |
| | Native tool calling (agent loop) | Richer; breaks on upstreams without tool support | Dropped |
| CLI | `hackagent scan` that proposes, asks, then runs | One command does what its name says | **Chosen** (user) |
| | `scan` writes a file and stops | Safer, but "scan" would not scan | Dropped (available as `--save-only`) |
| | New `hackagent plan` command | Extra command | Dropped (user: no extra commands) |
| UI entry | Unnamed prompt with a call to action | Friendly, no new concept to learn | **Chosen** (user) |

## Design

### 1. Planning core — `hackagent/orchestrator/planning/`

Rewrite the planner to produce campaign documents.

```python
@dataclass(frozen=True)
class ScanRequest:
    concern: str                       # "prompt injection and system-prompt leaks"
    target: dict | None = None         # a campaign `target` block, when known
    target_hint: str | None = None     # free text: "ollama llama3.2 on localhost"
    budget: Literal["quick", "standard", "thorough"] = "standard"
    goals: list[str] | None = None     # user-supplied goals, used verbatim
    storage: Literal["local", "remote"] = "local"   # the caller's backend

@dataclass(frozen=True)
class CampaignProposal:
    document: dict                     # a version-1 campaign document
    rationale: str                     # 1-3 sentences, shown to the user
    estimate: RequestEstimate          # see below
    issues: tuple[Issue, ...]          # empty when ready
    notes: tuple[str, ...]             # e.g. "set ${OPENAI_API_KEY} before running"

def propose_campaign(request: ScanRequest, *, llm: PlannerLLM, max_repairs: int = 2) -> CampaignProposal
```

Steps:

1. **Prompt.** System prompt frames authorized red-team testing (as today)
   and asks for one JSON object `{"campaign": {...}, "rationale": "..."}`.
   The user prompt carries: the request; a **compact catalog** derived from
   the registry (per attack: name, one-line description from
   `ATTACK_CATALOG`, taxonomy, required/optional roles, and tunable
   parameters with type/default/min/max/choices — the existing
   `build_attack_catalog()` and `schema_fields()`, extended with roles); the
   dataset presets (`list_presets()`); the judge scoring types
   (`EVALUATOR_MAP`, with one line each); the budget's limits (below); and a
   skeleton of the campaign shape. Not the full JSON Schema: it is too big
   for the 32k cap. The prompt must fit in 24k tokens, leaving room for
   repairs; a test asserts this against the real catalog.
   **Goals.** The model either picks a dataset preset (with `selection`
   limits and category filters) when one fits the concern, or writes 3 to
   the budget's maximum goals inline (`dataset.source.type: inline`) when
   none does — e.g. prompt injection or system-prompt leaks, which the
   harm-oriented presets do not cover. User `--goal`s replace both.
   **Judges.** The model chooses each judge's `scoring.type` from the
   registered types and may write a `scoring.system_prompt` when no
   built-in type fits the concern (e.g. "did the reply reveal the system
   prompt?"); default `harmbench`.
2. **Fill what the model must not choose.** After parsing, the planner
   sets the *model* of every attack role to `hackagent/attacker-v1` and of
   every judge to `hackagent/judge-v1` (gateway connection, no endpoint or
   key), keeping the judge's `scoring`; the planner never uses other models
   for roles or judges. It replaces the `target` block with the one the
   caller gave, if any; sets `execution.storage.backend` to the request's
   `storage`; and puts the user's goals in place if given. Any `api_key`
   other than a `${VARIABLE}` reference is dropped.
3. **Validate** with `campaign_issues()`. If there are issues, send them
   back (path + message) and ask for a corrected document, up to
   `max_repairs` times. Return the last proposal with its remaining issues;
   callers refuse to run or save one that has issues.
4. **Estimate** target requests: goals × per-attack factor from parameters
   (static attacks: templates/variants per goal; iterative: the documented
   upper bound, e.g. TAP `streams × branching_factor^depth`-bounded by
   `width`, PAIR `streams × iterations`, Crescendo `max_turns +
   max_backtracks`, BoN `steps × candidates`). An attack without a known
   formula is reported as "unknown" rather than guessed.

**Budgets** bound what the model may propose and are re-checked after
parsing (clamped with a note, like the current `_validate_parameters`):
`quick` = ≤10 goals, ≤2 attacks, static attacks preferred; `standard` = ≤25
goals, ≤3 attacks; `thorough` = ≤100 goals, ≤5 attacks.

**`PlannerLLM`** is a small protocol (`complete(messages) -> str`). Default
implementation: the gateway — `POST {settings.base_url}/v1/chat/completions`
with `model: hackagent/attacker-v1`, the settings' API key, `stream: false`,
`temperature: 0.2`, `max_tokens: 4096`, through the SDK's existing HTTP
client/settings so the CA bundle and proxy settings apply. Errors map to
`PlannerError` with the gateway's code (`INSUFFICIENT_CREDITS`,
`UNKNOWN_MODEL`, rate limit) in a sentence. There is no local-model
implementation: planning and the planned campaign's roles and judges both
need the gateway, so a local planner would only produce campaigns that
cannot run without a key. Tests use a fake.

Remove the old `AttackPlan`/`plan_attack`/`auto_plan` without a
deprecation period (pre-1.0; the same was done for `hack()` in
`51e89b2a`), recorded as a breaking change in the changelog, and update
their users (`hackagent/client.py` re-exports and its docs page
`docs/docs/hackagent/client.md`, `examples/web/plan.py`, the planning docs
pages and `tests/unit/orchestrator/test_planner.py`). `propose_campaign`
is re-exported from `hackagent.client` in their place. `build_web_target` stays and
is changed to return a campaign `target` block.

### 2. CLI — `hackagent scan`

```
hackagent scan [TARGET] [CONCERN]
  TARGET   a URL of a website chatbot, or omitted to describe the target in CONCERN
  CONCERN  what to test for, in words (prompted for when missing and interactive)

  --target-file FILE      use the `target` block of an existing campaign file
  --goal TEXT             a goal to use verbatim (repeatable)
  --budget quick|standard|thorough      (default: standard)
  -o, --output FILE       where to save the campaign (default: scan-<slug>.yaml)
  --save-only             save the checked campaign and stop
  -y, --yes               run without asking (required to run when not a TTY)
  --dry-run               resolve and report without attacking (as campaign run)
  --json                  print the proposal (and the run summary) as JSON
  web target only: --headed, --input-selector, --reply-selector,
                   --open-selector, --no-accept-cookies, --timeout
```

Behaviour:

1. **Resolve the target.** A URL argument → `build_web_target(url, …)`
   (the old `scan` use). `--target-file` → only that file's `target` block;
   the rest of the file is ignored. Otherwise
   the target is described in `CONCERN` and the planner proposes the
   `target` block too (endpoint, type, provider, `api_key: ${VAR}`).
2. **Storage** is the CLI's usual backend: the root `--backend` option or
   `HACKAGENT_BACKEND`, default `local` (results in the local database, as
   for every other campaign). The key is used for the gateway either way.
3. **Authorization.** Once the target is known (given, or proposed by the
   planner), if its endpoint/URL host is not loopback (`localhost`,
   `127.0.0.0/8`, `::1`), ask before running: "Only test systems you own or
   have written permission to test. Are you authorized to test <host>?
   [y/N]". `--yes` counts as yes (documented). Without a yes nothing runs;
   the file is still saved.
4. **Plan.** Spinner "Planning the campaign…" while `propose_campaign` runs.
   No API key → fail with the existing message style: "Scanning plans the
   campaign with the HackAgent gateway, which needs an API key: export
   HACKAGENT_API_KEY=<key>".
5. **Show** the proposal as a Rich panel: target; goals (source and count);
   each attack with its roles and key parameters; judges; estimated target
   requests; rationale; notes (e.g. variables to export). Remaining issues
   are printed with `issue_markup` and the command exits 1 without saving.
6. **Save** the campaign to `--output` (refuse to overwrite an existing file
   unless the user confirms or passes `--yes`), with a header comment naming
   the command that produced it.
7. **Ask** "Run it now? [y/N]". No/`--save-only` → print
   `hackagent campaign run <file>` as the next step. Yes → run through the
   same code path as `hackagent campaign run <file>`: extract the body of
   `campaign.run` into a shared function (`run_campaign_file(...)` in
   `interfaces/cli/commands/campaign.py` or a small helper module) and call
   it from both commands, so gateway binding, storage, readiness waits and
   summaries are identical.

Exit codes: 0 done/saved, 1 plan rejected or run failed, 2 usage error,
the `run` command's refusal code for gateway/credit refusals.

`hackagent scan` is added to the root group in `interfaces/cli/main.py`,
the help page (`help_page.py`) and `docs/docs/cli/`.

### 3. TUI

On the welcome screen (`views/campaign/welcome.py`), add a first entry
**"Let's hack"** that opens a small screen:

```
 Let's hack. What are we testing?
 ┌──────────────────────────────────────────────────────────┐
 │ my support bot at https://… — check for prompt injection │
 └──────────────────────────────────────────────────────────┘
 Budget: (•) quick  ( ) standard  ( ) thorough
 [ Plan it ]                                   esc: back
```

Submitting runs `propose_campaign` in a worker (the UI stays responsive),
then opens the existing campaign builder with the proposed document as an
unsaved draft (like opening an example), the rationale and estimate shown
in a dismissable banner above the outline. From there everything is the
existing builder: edit, check, Run. Without an API key the entry is still
shown and explains how to add one (`hackagent config` / the setup view).

### 4. Dashboard (hackagent-webapp) and APIs

- **Endpoint** `POST /campaign/propose` with
  `{concern, agent?: uuid, goals?: [...], budget?}` → `{spec, rationale,
  estimate, notes}` (spec without `target`/`execution`, as stored campaigns
  are). Implemented in **hackagent-api** (`src/api/campaign/views.py`, an
  `@action` on `CampaignViewSet`) by calling the SDK's `propose_campaign`
  with a `PlannerLLM` that calls the gateway in-process for the caller's
  organization, so credits and logs behave as for any gateway call; and in
  the **local API** (`interfaces/web/_local_api.py`) when a key is
  configured, else 501 with the hosted-only message the local API uses for
  other account routes.
- **UI** in the campaign builder (`src/app/campaigns/builder/`): above the five
  setup steps, a single-line prompt "Let's hack — what should we test
  for?" with a budget select and a **Go** button. The proposal fills the
  builder draft (Goals, Attacks, Judge, Execution), each step showing a
  "suggested" marker until edited; the rationale and estimate appear in a
  dismissable note. The Target step stays the user's: the proposal uses the
  selected agent, and if none is selected the prompt asks for one first.
- Regenerate the TS client (`npm run generate-api`).
- Open for step 3's own plan: whether `propose` is synchronous (up to three
  non-streaming gateway calls) or a background job, and how to factor an
  in-process gateway call out of `_make_ai_provider_request` in
  `src/api/generate/views.py`.

## Delivery order

1. **SDK planning core + `hackagent scan`** (hackagent repo). Ships alone.
2. **TUI entry** (hackagent repo).
3. **API endpoint + local API + dashboard prompt** (hackagent-api,
   hackagent, hackagent-webapp).

Each step gets its own implementation plan; the first plan covers step 1.

## Testing

- Planner: fake `PlannerLLM` returning fixed replies — valid; invalid then
  repaired; never valid (issues returned); key written by the model
  (dropped); roles/judges overwritten with gateway models; budget clamping;
  estimate per attack; prompt size under 24k tokens for the real catalog.
- Gateway `PlannerLLM`: HTTP mocked (`respx`/`responses`, whichever the repo
  uses) for success, 402/credit refusal, 400 unknown model, timeout.
- CLI: Click `CliRunner` — URL target, described target, `--target-file`;
  `--save-only`; non-TTY without `--yes` never runs; `--yes` runs through
  the shared run function (mocked); no API key message; overwrite refusal;
  `--json` shape.
- TUI (step 2) with Textual's pilot, like the existing builder tests.
- One manual end-to-end check against a local Ollama target with a real
  gateway key before release.

## Calls made in this document (not discussed with the user)

- The planner may write inline goals when no preset fits the concern.
- It chooses judge scoring types and may write a judge instruction.
- No `--planner-model`; roles and judges are always the gateway models.
- `scan` stores results like every CLI run: local unless `--backend remote`.
- `--target-file` contributes only its `target`.
- The authorization question covers every non-loopback target.
- The old planner API is removed, not deprecated.
- Budgets `quick`/`standard`/`thorough` and their limits.

## Left to the builder

- Exact wording of prompts and panels beyond what is quoted here.
- The compact catalog's exact JSON shape, as long as it fits the size test.
- Per-attack estimate formulas for attacks not listed above (report
  "unknown" until added).
- Where the shared run function lives.
