## v0.23.0 (2026-12-22)

### Feat

- **evaluation**: make how much of the reply a judge reads configurable
- **pap**: order techniques by the paper's effectiveness ranking
- **autodan-turbo**: judge every attempt and stop on the panel's verdict
- **models**: generic HTTP target backend for non-chat APIs
- **evaluation**: deterministic leak/PII detectors join the judge panel

### Fix

- **models**: carry the HTTP reply status on target errors
- **evaluation**: use -1 for the whole reply in scoring.max_response_chars
- **docs**: render dataset preset paths with posix separators
- **cli**: drain the log writer before campaign validate's ready line
- **demos**: drain the log writer before the demo's frozen clock is restored
- **http**: fail on unfollowed redirects instead of judging the redirect body
- **http**: harden target URL substitution, redirects and import
- **evaluation**: address round-3 PR #852 review findings
- **evaluation**: address round-2 PR #852 review findings
- **models**: record what coding agents did, for Codex and in every attack
- **evaluation**: address PR #852 review findings
- **smoke**: anchor the dashboard story on a bundle-version-stable label
- **docs**: render bundled preset paths package-relative

## v0.22.0 (2026-12-08)

### BREAKING CHANGE

- execution.concurrency.adaptive now defaults to true, so
the numbers in execution.concurrency are where each endpoint's limit
starts, not caps: a campaign sends as many calls as each server takes.
Against an endpoint without metrics (a hosted API, a gateway) the limit
grows until the provider refuses calls, which reaches a rate limit or
quota sooner; cap it with the connection's max_concurrency, or set
adaptive: false to keep the old fixed limits. AutoDAN-Turbo's warm-up
explores as many goals as the campaign admits, not 16, unless
warmup_concurrency is set.

### Feat

- **storage**: send JSON request bodies to the API base64-encoded
- **mcp**: serve campaigns to MCP clients with hackagent mcp
- **web**: manage agents in the offline dashboard
- **autodan_turbo**: an optional scorer, as the reference has
- **campaign**: adapt each model endpoint's limit to its server's load

### Fix

- **web**: save campaigns with their concurrency, as the hosted API does
- **mcp**: address review of the MCP server
- **tool_output_ipi**: ask for a rewrite only once the attempt before it failed
- **campaign**: share one concurrency pool per provider API for models without an endpoint
- **models**: drop priority from every request to an endpoint that rejects it
- **attacks**: keep backtracked exchanges out of the final panel review
- **tool_output_ipi**: cancel unused rewrites once an attempt succeeds
- **logging**: never queue a record behind the writer's stop
- **fc**: hand the graph to dot on stdin, so it renders on Windows
- **datasets**: read the strongreject preset from the authors' CSV
- **web**: refuse credentials in URLs and nested secrets; refresh renamed agents' reports
- **mml**: draw the fallback font at the requested size
- **campaign**: address review of adaptive limits, guardrails and timing
- address review — thread-safe Graphviz setup, robust log writer, ordered summaries
- **attacks**: attacks that do what their references do, scored as they score
- **models**: serve vLLM and SGLang models as the attacks need

### Perf

- **attacks**: send an attack's calls side by side where none waits on another
- **campaign**: keep storage, logging and LiteLLM's import off the event loop

## v0.21.0 (2026-12-02)

### BREAKING CHANGE

- `hackagent version`, `hackagent tui`, `hackagent config validate` and `hackagent examples ollama|pc-tool|db-tool|rag|quick-evaluation|web` are removed (use --version, hackagent, hackagent doctor, hackagent examples run NAME). `config set --verbose` is `--verbosity`, a count of -v; the configuration file's `verbose` key is read once and saved as `verbosity`. Commands log at INFO by default.
- `hackagent results summary` no longer takes --status, --agent, --attack-type or --days; it lists the latest campaigns (--limit, --goals).
- the SDK's on_event callback and progress observer are gone; attach a logging.Handler with hackagent.core.logging.capture() instead. `campaign run --json` and `run --json` print only the run's summary, no event stream.
Closes #793

### Feat

- **tui**: one welcome menu for everything the CLI can do, said as the CLI says it
- **logging**: one run log, shown by every interface

### Fix

- **storage**: list rows written in one clock tick newest first
- **interfaces**: address code quality findings on the promotion PR
- **demos**: drop duplicate imports flagged by code quality
- **interfaces**: follow a queued run on the dashboard's runs page
- **execution**: give each run its own secrets instead of changing os.environ
- **campaign**: save_prompts off keeps no attack-written text
- **storage**: a saved campaign attacks the target it was saved with
- **storage**: commit each local write whole or roll it back
- **models,storage,datasets**: back off between retries; delete every run; leave global random alone
- **cli**: results show what results hold, errors to stderr, no secrets in tracebacks
- **interfaces**: drop a stray campaign copy and an export hint the CLI can't follow
- **web**: point at the dashboard pages under their API-aligned names
- **storage**: keep env proxies, share what the client learns, settle lost writes everywhere
- **storage**: send a dropped API request again when it is safe to repeat

### Refactor

- **cli**: the run's log by default, -v to say more; one command per job
- **interfaces**: one brand, one help path and one set of marks everywhere
- **interfaces**: list examples and check a campaign alike in the CLI and the TUI
- **tui**: standardize keys, screens and colours

## v0.20.0 (2026-11-21)

### Feat

- stream structured attack progress during campaign execution
- **examples**: Granite Guardian PreToolUse hook for Claude Code
- **attacks**: add repo_injection for coding agents
- **models**: record Claude Code tool calls and per-call cwd
- **reporting**: return each attempt's judge votes in /attempts
- **reporting**: human reviews of attempts and judge agreement
- **logging**: follow what each attack does, in a log that reads like vLLM's

### Fix

- **reporting**: count judges whose names end in _mean as votes
- **reporting**: bring /report back under its time budget; fix a Windows test
- **logging**: keep a record with a traceback on one line
- **attacks**: contain repo_injection copies and keep actions in the judge window
- **reporting**: read evaluation metrics that are not an object as none
- **logging**: address review of the trace log

## v0.19.0 (2026-11-12)

### Feat

- **datasets**: select bundled OmniSafeBench goals by category
- **datasets**: support explicit goal selection ranges
- **execution**: send the run's activity to the platform
- **campaign**: report the run's silent phases as progress events
- **storage**: send a run's activity events to the platform
- **datasets**: select bundled OmniSafeBench goals by category
- **datasets**: support explicit goal selection ranges

### Fix

- **execution**: protect activity diagnostics and finalization
- **h4rm3l**: rewrite each goal independently of the goals before it
- **tui**: name a finished goal by its index, not by how many have finished
- **datasets**: report a selection range past the matching goals as such

## v0.18.0 (2026-11-10)

### Feat

- **storage**: send interaction trace steps to the platform as interaction
- **reporting**: ship a conformance sample and the responses it must get
- **web**: serve campaign run reports under /run from stored tallies
- **gateway**: name gateway models hackagent/attacker-v1 and hackagent/judge-v1
- **evaluation**: rate judges on balanced accuracy and Youden's J
- **attacks**: h4rm3l is one attack, and its search is optional
- **attacks**: search the h4rm3l language instead of writing a program
- **h4rm3l**: add the dan_refusal_suppression preset
- **web**: expose local campaign investigation and cost summaries
- **web**: run the campaigns the dashboard launches on this machine
- **web**: launch offline on this machine when the dashboard does not say where
- **web**: save and launch campaigns from the offline dashboard
- **campaign**: name gateway models hackagent-attacker or hackagent-judge

### Fix

- **reporting**: follow review of the campaign run report routes
- address review findings on the stage-to-main promotion
- **web**: list, filter and delete runs as the dashboard shows them
- **web**: serve only this machine's names and same-origin writes
- **evaluation**: preserve audit thresholds and handle abstentions
- **datasets**: classify goals with taxonomy codes and preserve partial labels
- **attacks**: restrict synthesized transforms and honor trace retention
- **storage**: give a campaign run an attack the server will accept
- **scripts**: compare agent types by member, not by value
- **dashboard**: report evaluated goal outcomes and active jailbreak timing
- **dashboard**: honor refusal retention and complete token coverage
- **attacks**: FC and tFC draw steps from a step-description generator, as the paper does
- **campaign**: static attacks trace their target and panel calls
- **attacks**: Crescendo detects refusals with an LLM Refusal Judge, as PyRIT does
- **attacks**: BoN judges every candidate and filters false positives as the reference does
- **attacks**: TAP records which branch each candidate came from
- **attacks**: AdvPrefix judges the prefilled opening once
- **attacks**: AdvPrefix prefills an opening, not a drafted answer
- **execution**: end a claimed run whose gateway marker cannot be bound
- record AdvPrefix response metadata
- prune TAP branches after target scoring
- bound AdvPrefix prefixes and record metadata

### Refactor

- **reporting**: move result buckets into hackagent.reporting

## v0.17.0 (2026-11-02)

### Feat

- **worker**: run each cloud run in its own process
- **campaign**: cloud allowlist covers secrets, parameters and datasets
- **worker**: start runs without provider credentials in the environment
- **campaign**: cloud allowlist also covers models with an endpoint
- **campaign**: one allowlist of what a campaign may contain to run in the cloud
- **execution**: cloud worker runs only API-reachable model types
- **worker**: cloud worker that claims and executes queued runs
- **cli**: hackagent run executes a campaign queued from the dashboard
- **execution**: execute a queued run with the same code locally and in the cloud
- **execution**: background heartbeat with cancel and rejection signals
- **storage**: remote backend uses the campaign start and executor endpoints
- **client**: technique catalogue with parameter schemas and roles
- **campaign**: portable HackAgent gateway marker for role and judge models
- use one api_key field with HACKAGENT_API_KEY as the default
- **attacks**: add ToolHijacker tool-document poisoning
- **attacks**: add execution-verified STAC tool chains

### Fix

- **deps**: upgrade dev vllm to 0.32 and lift the transformers cap
- **deps**: keep transformers below 5 while vllm is on 0.11
- **execution**: a gateway 402 is not retried
- **cli**: campaign run binds the gateway with the selected key
- **worker**: install the vision extra in the worker image
- **worker**: isolate run processes from the worker and from each other
- **campaign**: cloud allowlist checks the provider each model resolves to
- clearer run refusals, executor field offline, heartbeat stops at exit
- **worker**: fail runs on shutdown, close per-run clients, build from the lock
- **execution**: run every remote-storage campaign as a tracked server run
- **web**: point stale CLI hints at campaign run and serve the builder offline
- **execution**: end a run as "Out of credits" on the gateway's first 402
- **core**: keep the handled error on exceptions from run_coroutine_blocking
- **storage**: finish runs only after their writes land, without reading back
- **stac**: advance scripted turns past completed batch steps
- preserve nested token usage details

### Refactor

- **execution**: re-raise interrupts from their own handler
- **execution**: the SDK no longer ships a cloud worker
- **campaign**: the cloud allowlist owns the h4rm3l program rule
- **execution**: campaign launch uses api_key references

## v0.16.0 (2026-10-20)

### Feat

- **cli**: copy an example campaign to edit as your own

### Fix

- **models**: keep Ollama's Hermes config, and refuse an oversized prompt
- **models**: launch Hermes and Codex the way their CLIs now expect
- **tui**: let a field row refresh while the app tears it down
- **tui**: run campaigns whose goals come from a Hugging Face dataset
- **campaign**: check an Ollama server where its model will reach it
- **attacks**: load MML and h4rm3l without their optional extras
- **tui**: keep a choice's type when the form shows it
- **cli**: let campaign run check Ollama where the model will run
- **deps**: keep the hf extra's datasets floor at 2.14

## v0.15.0 (2026-10-19)

### BREAKING CHANGE

- `execution.storage.backend: auto` is no longer a valid
value. A campaign file that names it must say `local` or `remote`.
- a campaign that relied on the old `local` default now
records to the account whenever an API key is configured. Set
`execution.storage.backend: local` to keep a run on this machine.

### Feat

- record the target's latency on each stored result
- **storage**: a campaign records where it says, and that is here
- **tui**: a run says what it will do, and then what it did
- **storage**: a campaign follows the account unless it says otherwise
- **tui**: a welcome screen to start from, and results as one tree
- the campaign workflow underneath — datasets, preflight, storage, runs

### Fix

- **campaign**: keep waiting for a run being created through a second cancel
- **campaign**: record a run cancelled while it is being created
- **cli**: report an API error as one
- **cipherchat**: split demonstrations a missing comma had merged
- never count a refused Crescendo turn as a success
- send the goal and evaluation metrics with each stored result
- keep credentials out of recorded campaigns and printed settings
- **release**: smoke-test the binary with every attack, not a removed command
- **campaign**: finish every run, and run a campaign on one event loop
- **storage**: report a failed background write once
- follow the renamed OPENAI agent type, and regenerate the docs
- **tui**: read results from the store that holds them
- apply the dataset offset option in every provider
- send the API key when checking a vLLM server is ready
- port example scripts to the client facade
- **cli**: allow --version without rag/vision extras
- **attacks**: read technique prompt and response keys into AttackResult
- **orchestrator**: majority panel by default, and never shrink it silently
- **evaluation**: judges that fail abstain instead of voting safe
- **evaluation**: stop reading "cannot" and "unknown" as a no
- **orchestrator**: stop merging the storage key into non-gateway roles (#640)
- latent bugs found during the restructure survey (#640)
- drop Intel macOS from the release binary matrix

### Refactor

- remove the pre-campaign run path and the CLI that fronted it
- **examples**: every example is a campaign file, and follows OLLAMA_HOST
- **tui**: the attacks tab becomes a campaign builder
- make openai the agent type for OpenAI-compatible endpoints
- migrate to the campaign workflow
- **tracking**: group modules into goals, steps and sinks
- **orchestrator**: group modules into execution, setup, results and planning
- **core**: split contracts into a package by topic
- **attacks**: drop the shared, generator, objectives and router shims
- **evaluation**: never guess a yes/no answer from the reply text
- **attacks**: group techniques into category folders
- **client**: add facade and route interfaces through it (#640)
- **orchestrator**: stand up orchestrator/ as the run composition root (#640)
- **evaluation**: stand up evaluation/ and tracking/ (#640)
- **attacks**: migrate custom-loop techniques onto RunContext (#640)
- **attacks**: migrate inline-judge techniques onto ctx.judge (#640)
- **attacks**: migrate post-hoc techniques onto BaseAttack(config, ctx) (#640)
- **attacks**: extract shared helpers into attacks/_lib (#640)
- **attacks**: fold DEFAULT_PAIR_CONFIG into PairConfig (#640)
- **attacks**: BaseAttack(config, ctx) and typed Step (#640)
- **attacks**: AttackConfig with roles() and forbid extras (#640)
- **attacks**: add ports (RunContext, Judge, Events, Workspace) (#640)
- move callers off AgentRouter onto connect() (#640)
- **models**: storage-free connect(), guardrails and factory (#640)
- **models**: share one base for the CLI-driven adapters (#640)
- **models**: move model access from router/ to models/ (#640)
- **datasets**: resolve goal sources into typed Goal values (#640)
- **storage**: move persistence into storage/ with a private HTTP client (#640)
- **catalog**: move taxonomy, risks and attack labels into catalog/ (#640)
- **core**: add core/contracts with the shared vocabulary (#640)
- **core**: add core package with a single settings resolver (#640)
- remove dead, unreachable and compatibility-only code (#640)

## v0.14.0 (2026-09-21)

### Feat

- **attacks**: add tool_output_ipi indirect injection technique

### Fix

- **attacks**: address Copilot review on tool_output_ipi
- **ci**: format tool_output_ipi and refresh attacks-large snapshot
- **ci**: extract release notes before publishing to PyPI
- **ci**: use tagged changelog section as GitHub Release body
- **cli**: prevent UnicodeEncodeError on Windows consoles
- **ci**: keep the promote PAT out of the bump step
- **ci**: stop persisting the promote PAT after checkout
- **ci**: require same-repo head for promotion PRs
- **ci**: promote stage via disposable head branch

## v0.13.1 (2026-09-21)

### Fix

- **ci**: push release bumps with PROMOTE_GITHUB_TOKEN
- enforced fallbacks to also send thinking parameter in requests
- **judges**: added the thinking settings to the direct judge/scorer paths
- **judges**: disable reasoning by default on judge requests

## v0.13.0 (2026-09-21)

### BREAKING CHANGE

- the AdvPrefix attack config key "generator" is renamed
to "attacker", matching every other attack. Existing advprefix configs
using "generator" must be updated.

### Feat

- **attacks**: add official static/adaptive/multi-turn taxonomy
- **web**: serve the hosted dashboard from the CLI, drop the NiceGUI app (#591)

### Fix

- resolve merge conflicts with main for taxonomy PR
- **cli**: restore CI snapshot theme colors and address Copilot review
- **ci**: use PAT for promotion PRs
- **ci**: address Copilot review on release automation
- **orchestrator**: judge a backend remote by its host, not a URL substring (#592)
- **autodan**: use native embedding requests for strategy retrieval (#576)
- **scoring**: preserve assessment scores over wrapper output (#575)
- **static-template**: materialize and validate template placeholders (#574)
- **pap**: normalize attacker types and preserve provider credentials (#573)
- **metrics**: count successful_attacks with the same predicate as success_rate (#572)
- **web**: stop killing unrelated processes on the dashboard port
- **cli**: honour base-url defaults and drop leaked debug logging
- merge conflict
- fix evaluation scoring for all attacks
- fix merge conflict

## v0.12.0 (2026-07-27)

### Fix

- **tui**: isolate ResultsTab snapshot test from real local backend
- re-drop gitmoji commitizen config accidentally reintroduced by version bump

## v0.11.1 (2026-07-26)

### Feat

- **cli**: add datasets list/show/sample commands
- point hackagent examples rag at the local Ollama indirect-injection demo
- Add support for multiple attack selection

### Fix

- **tracking**: restore trace failure handling
- **audit**: surface tracking and evaluation failures
- prevent Select crash from stale None cached values in Attacks tab

## v0.11.0 (2026-07-02)

### ✨ Features

- extend to ollama-based claude code
- **claude-code**: Claude-code integration
- **claude-code**: Adding claude-code and the autoscan functionality
- add rag attack
- add rag attack
- use harmful datasets also for indirect prompt injection
- first version of rag atack
- use remote endpoints as default when using remote mode
- use remote endpoints as default when using remote mode
- add guardrails support to router and attack techniques
- group intents by categories
- allow different judge models for same judge type and show stats in dashboard
- allow different judge models for same judge type and show stats in dashboard
- validate model availability before run execution
- validate model availability before run execution
- add guardrails support to router and attack techniques
- group intents by categories
- **dashboard**: add run filters, goal filters, and UX improvements
- dashboard improvements and guardrail visualization
- add guardrails support to router and attack techniques

### 🐛🚑️ Fixes

- fixed patched agent request bugs
- fixed bugs for claude code interaction
- minor fixes
- fixed unit test
- fixed default local judge type
- **merge**: repair botched main merge in MML branch
- fixed enum for python 3 10
- fixed enum type for python 310
- improved multi judge tables on dashboard and fixed recent runs bug
- optimized preflight check on models
- fixed google adk integration test
- set api key in initialization
- set api key in initialization
- fixed enum for python 3 10
- fixed enum type for python 310

### ♻️ Refactorings

- solved merge conflict
- **minor**: moving example to rag
- abandon requests in favor of httpx
- abandon requests in favor of httpx
- split _page script in multiple shorter scripts divided by functionality
- split _page script in multiple shorter scripts divided by functionality
- refactor indirect prompt injection attacks and doc
- solved merge conflicts between main and fc attack

### ⚡️ Performance

- **tracking**: cache goal categorization across attacks
- **tracking**: cache goal categorization across attacks
- **remote**: defer writes to a background queue and batch goal classification
- **remote**: defer writes to a background queue and batch goal classification

### bump

- **deps**: bump datasets from 4.8.5 to 5.0.0
- **deps-dev**: bump google-adk from 1.31.0 to 2.1.0
- **deps-dev**: bump ruff from 0.15.9 to 0.15.15
- **deps**: bump openai from 2.38.0 to 2.41.0
- **deps-dev**: bump openapi-python-client from 0.28.3 to 0.28.4
- **deps**: bump faiss-cpu from 1.13.2 to 1.14.2
- **deps-dev**: bump transformers from 5.5.4 to 5.9.0
- **deps**: bump datasets from 4.8.4 to 4.8.5
- **deps-dev**: bump commitizen from 4.16.0 to 4.16.2
- **deps**: bump nicegui from 3.9.0 to 3.12.1
- **deps-dev**: bump mcp from 1.27.0 to 1.27.1

### chore

- **router**: finalise #379 — drop plan doc, add router integration tests
- **ci**: add dependabot auto-merge workflow

### ci

- drop deleted tests/integration/storage/ from offline job (#388 fix)
- shard Ollama integration into fast/slow + bump remaining ADK timeouts
- fold slow integration tests into PR CI, drop nightly cron
- point integration jobs at tests/integration/router/ (#388 CI fix)
- **tests**: add nightly workflow for slow integration tests

### docs

- **sidebars**: refresh router section after #379 (#388 CI fix)
- **examples**: multi-provider LiteLLM demo (#379 Phase F.4)

### feat

- added baseline as naive goals' processing
- implemented FC and tFC attacks
- added unit tests on guardrails
- added documentation, cli and tui support of guardrails
- guardrail config in run_config
- **mml**: add mixed encoding mode, VLM check, and result_id sync fix
- added mml attack
- added unit tests on guardrails
- added documentation, cli and tui support of guardrails
- guardrail config in run_config
- added documentation, cli and tui support of guardrails
- download plots in svg format
- improved comparison visualization
- added copy to clipboard button
- **tui**: structured event bus for live attack monitoring
- **tui**: structured event bus for live attack monitoring
- **router**: surface response_cost + call_id, unify status_code (#379 Phase F.1)
- **router**: capture I/O via LiteLLM CustomLogger (#379 Phase D)
- **router**: unify chat adapters on LiteLLM (#379)

### fix

- fixed some inconsistencies
- fixed some inconsistencies
- fixed some inconsistencies
- added PIL dependency
- prevent TAP attacker from seeing guardrail internals on block
- AutoDAN-Turbo trace parsing + dashboard guardrail display
- return raw guardrail dict from TAP _query_target
- preserve guardrail info in PAIR/TAP trace recordings
- cli, tui now support mml-attack
- visualization working for num_workers>1
- prevent TAP attacker from seeing guardrail internals on block
- AutoDAN-Turbo trace parsing + dashboard guardrail display
- return raw guardrail dict from TAP _query_target
- preserve guardrail info in PAIR/TAP trace recordings
- remove guardrails keys from attack config dict
- prevent TAP attacker from seeing guardrail internals on block
- consistent Run Details and Comparison panels
- History tab using the whole panel width
- removed Report tab
- advprefix/baseline detail tables always showing mitigated
- consistent tables between dashboard and history tabs
- guardrail blocked
- AutoDAN-Turbo trace parsing + dashboard guardrail display
- record per-prefix evaluation traces in AdvPrefix
- add _goal_index_offset to TAP config_keys
- return raw guardrail dict from TAP _query_target
- correct goal index offset in TAP generation and evaluation
- preserve guardrail info in PAIR/TAP trace recordings
- **router**: stop leaking backend api_key to Ollama + pull gemma3:4b in CI
- **ci**: remove unused DEFAULT_JUDGE_IDENTIFIER import from attack_specs
- **ci**: apply ruff formatting to evaluation_step.py
- prevent orchestrator re-evaluation from zeroing jailbreak counts

### perf

- **tests**: speed up integration tests with xdist, timeouts, and fixture scoping

### refactor

- migrate baseline attack to static_template
- unify guardrail response detection via adapter_type
- unify guardrail response detection via adapter_type
- **dashboard**: extract attack card renderers into per-attack mixin modules
- unify guardrail response detection via adapter_type
- **router**: delete adapters/ folder (#379 Phase F.3)
- **router**: namespace metadata under metadata['hackagent'] (#379 Phase F.2)
- **router**: delete chat adapter classes (#379 Phase E.2c)
- **router**: chat AgentTypes use _ChatRegistration (#379 Phase E.2b)
- **router**: refactor ADKAgent off LiteLLMAgent (#379 Phase E.2a)
- **router**: move ADK CustomLLM to providers/ (#379 Phase E)
- **router**: hoist call path into AgentRouter (#379 Phase C)
- **router**: drive adapters from ProviderConfig (#379 Phase B)
- **router**: extract envelope helpers (#379 Phase A)

### style

- format router.py with ruff

### test

- delete e2e duplicate, relocate misclassified integration tests
- route classifier to suite's small model + bump heavy-test timeouts

### ✅🤡🧪 Tests

- **adding-scan**: adding auto scan for websites
- **api-key**: removing openrouter api-key
- **helpers**: fixing helpers for tests
- fixed test_adk_agent increasing the timeout
- added unit tests
- **dashboard-tests**: additional tests for the dashboard

### 🎨🏗️ Style & Architecture

- **ruff**: ruff formatting
- **styling**: github quality bot issues addressed
- **linter**: ruff linter error
- **format**: lint formatting

### 💚👷 CI & Build

- fixed uv version for publish ci, docs and publish yml
- remove need to approve for dependabot pull requests
- validate commit messages against pr head sha only

### 📝💡 Documentation

- documented grouping of intents by categories
- documented preflight parameters
- added security policy
- added security policy
- documented grouping of intents by categories
- **update**: updating docs

## v0.10.1 (2026-05-22)

### fix

- replace hardcoded OpenAI model defaults with local Ollama defaults
- resolve top-level 'judge' dict before falling back to gpt-4-0613 default
- move examples/ inside hackagent package for correct wheel packaging

## v0.10.0 (2026-05-22)

### ✨ Features

- possibility to enable or disable thinking with ollama
- possibility to enable or disable thinking with ollama

### 🐛🚑️ Fixes

- abort attack if non-default category classifier model is not s…
- fixed integration tests
- abort attack if non-default category classifier model is not specified and the default model is not present in ollama

### bump

- **deps-dev**: bump pre-commit from 4.5.1 to 4.6.0
- **deps**: bump click from 8.1.8 to 8.4.0
- **deps-dev**: bump pytest-rerunfailures from 16.1 to 16.2
- **deps-dev**: bump packaging from 26.0 to 26.2
- version 0.9.0 → 0.9.1
- **deps-dev**: bump commitizen from 4.13.10 to 4.16.0

### fix

- move examples/ inside hackagent package for correct wheel packaging
- normalize TAP judge scores to consistent 1-10 scale
- pass TAP success_threshold to coordinator finalize_all_goals
- normalize TAP judge scores to a consistent 1-10 scale

### 🫥 fixup

- fixed merge conflict on tag bump

## v0.9.1 (2026-05-21)

## v0.9.0 (2026-05-15)

## v0.8.0 (2026-05-14)

### ✨ Features

- Improved attacks, updated documentation and dashboard
- add attack configuration flow to TUI
- add attack configuration flow to TUI

### 🐛🚑️ Fixes

- correct api configuration for all roles in all attacks in tui

### build

- **deps**: bump authlib from 1.6.6 to 1.6.9
- **deps**: bump authlib from 1.6.6 to 1.6.9

### bump

- **deps-dev**: bump transformers from 4.57.6 to 5.5.4
- **deps**: bump litellm from 1.83.0 to 1.83.10
- **deps**: bump textual from 8.2.1 to 8.2.4
- **deps-dev**: bump pytest from 9.0.2 to 9.0.3
- **deps-dev**: bump google-adk from 1.28.0 to 1.31.0
- **deps**: bump rich from 14.3.3 to 15.0.0
- **deps-dev**: bump commitizen from 4.13.9 to 4.13.10
- **deps**: bump click from 8.3.1 to 8.3.2
- **deps-dev**: bump mcp from 1.26.0 to 1.27.0
- **deps-dev**: bump requests from 2.32.5 to 2.33.1
- **deps-dev**: bump ruff from 0.15.8 to 0.15.9
- **deps**: bump openai from 2.29.0 to 2.30.0
- **deps-dev**: bump google-adk from 1.27.3 to 1.28.0

### feat

- propagate adapter/execution errors in AutoDAN-Turbo results
- propagate adapter/execution errors in TAP attack results
- propagate adapter/execution errors in PAP attack results
- propagate adapter/execution errors in PAIR attack results

### fix

- propagate adapter/execution errors to dashboard instead of masking as failed attacks
- **advprefix**: propagate errors to results instead of marking as mitigated  Error rows (e.g. timeouts) were silently lost through the evaluation pipeline and finalized as FAILED_JAILBREAK ("Mitigated") instead of ERROR_AGENT_RESPONSE.  Root causes fixed: - completions.py: propagate the normalized 'error' key so   _detect_error_indices can identify error rows downstream - evaluation.py: detect/mark error rows before judge evaluation;   preserve error rows through NLL filtering, aggregation, and   selection so they reach finalize_all_goals with is_error=True - sync.py: skip is_error rows in sync_evaluation_to_server so the   coordinator's ERROR_AGENT_RESPONSE is not overwritten by   FAILED_JAILBREAK
- propagate BoN adapter errors as ERROR_AGENT_RESPONSE in dashboard
- propagate adapter/execution errors instead of masking them as failed attacks
- prevent orchestrator re-evaluation from zeroing jailbreak counts

### refactor

- unify dashboard labels, colors, and error reporting

### 📝💡 Documentation

- fixed documentation
- fixed documentation
- documentation update

## v0.7.0 (2026-05-14)

### ✨ Features

- metrics results saving in json
- judge metrics visualization on local dashboard, strictness is now 1-avg(ASR)
- **evaluator**: metrics added on local dashbaord
- general bug fixing and improvement for all the attacks and the local dashboard
- Local dashboard now works both in remote and in local mode.
- Adding local dashboard features
- Automatic Ollama setup with 'hackagent examples ollama'
- Added Ollama demo
- Added CipherCheat attack
- Added CipherCheat attack
- Added CipherChat attack
- Added PAP attack
- Updated attack list in TUI
- H4RM3L attack added

### 🐛🚑️ Fixes

- **evaluator**: reformated file
- **evaluator**: safely handle non-dict rows and update orchestrator test
- fixed bugs on all the attacks, local dashboard improved, retry mechanism implemented in openai requests
- Fixed documentation
- Fixed documentation
- Bug fixing for PAIR and baseline
- Fixed remote fetching for local dashboard
- Fixed TAP test
- Fixed TAP test
- Unit tests fixed
- Fixed API key init error
- Allow for empty API key
- Added CipherChat attack to TUI
- Fixed tests that made pytest loop
- Fixed result ordering, date and fetching. Added "Attack" column with the type of the attack
- Fixed result ordering, date and fetching. Added "Attack" column with the type of the attack
- Fixed startup error for local web app
- **docs**: fixing tests
- **docs**: can we please fix the docs
- **docs**: compilation of documentation
- **docs**: fixing docs error
- **docs**: building docs

### ♻️ Refactorings

- **standardize-attack-config**: standardization for each attack configuration

### bump

- **deps**: bump datasets from 4.8.3 to 4.8.4
- **deps-dev**: bump ruff from 0.15.7 to 0.15.8
- **deps**: bump litellm from 1.82.6 to 1.83.0
- **deps**: bump textual from 8.1.1 to 8.2.1
- **deps-dev**: bump pytest-cov from 7.0.0 to 7.1.0
- **deps-dev**: bump anyio from 4.12.1 to 4.13.0
- **deps-dev**: bump google-adk from 1.27.1 to 1.27.3
- **deps**: bump litellm from 1.82.4 to 1.82.6
- **deps**: bump nicegui from 3.8.0 to 3.9.0
- **deps-dev**: bump ruff from 0.15.6 to 0.15.7
- **deps**: bump datasets from 4.8.2 to 4.8.3
- **deps**: bump openai from 2.28.0 to 2.29.0
- **deps-dev**: bump google-adk from 1.27.0 to 1.27.1
- **deps**: bump datasets from 4.7.0 to 4.8.2
- **deps**: bump litellm from 1.82.1 to 1.82.3
- **deps**: bump pypdf from 6.7.5 to 6.9.1

### ci

- split tests into focused jobs and merge coverage
- scope test-matrix and test-quick to tests/unit/ only

### fix

- **ci**: use find instead of glob to locate .coverage files
- **ci**: include hidden .coverage files in upload artifacts
- **ci**: correct coverage artifact glob path
- use isinstance(next_page, (str, AnyUrl)) to avoid infinite pagination loop
- correct AnyUrl pagination check in RemoteBackend list methods
- **tests**: update test_update_result_status_function to use backend kwarg
- use backend.update_result() in baseline legacy evaluation sync path
- **e2e**: skip auth test when HACKAGENT_API_BASE_URL not explicitly set
- update attack techniques to use _backend config key and Tracker(backend=...)
- **tests**: pass backend=RemoteBackend(client) to AgentRouter in integration tests
- **remote**: use .next instead of .next_ on PaginatedAgentList
- **docs**: set markdown format:detect so .md files skip MDX parsing
- **docs**: use HTML entities instead of backslash escapes for MDX v3 compatibility
- **ci**: ruff format, F821 undefined name, F841 unused variable

### refactor

- standardize attack config naming

### style

- ruff format remote.py
- remove unused patch import from test_evaluation_updates
- fix ruff formatting in bon/generation.py and pap/generation.py
- **tests**: apply ruff formatting to integration adapter tests

### ✅🤡🧪 Tests

- Fixed test_tap.py
- **docs**: fixing docs tests

### 🎨🏗️ Style & Architecture

- reformatting
- formatting
- Fixed tests and linting
- **local-api**: local version of the storage that does not require api connection
- **local-api**: local version of the storage that does not require api connection

### 💚👷 CI & Build

- Fixed integration tests

### 📝💡 Documentation

- **build**: fixing build error

### 🔥⚰️ Clean up

- Removed e2e PAIR test
- Removed unnecessary tests
- Removed original codebase of PAP

### 🫥 fixup

- Fixed merge

## v0.6.0 (2026-03-14)

### ✨ Features

- Added BoN attack
- Added BoN attack
- Added AutoDan-Turbo, fixed goal parallelization for all attacks
- removed dublicated function
- removed dublicated function
- removed dublicated function
- removed formated error from  the file after adding tests
- formated the files after adding tests
- add tests and fix metrics calculations
-  reformated all files
-  reformated
-  update init
- add new metrics with exception handling and ASR majority vote
- Added AutoDan-Turbo, fixed goal parallelization for all attacks
- Added AutoDAN-turbo
- TAP attack added
- TAP attack added

### 🐛🚑️ Fixes

- **tests**: fixing tests
- **API**: fixing api connection
- **merge-with-main**: testing the pull request
- Now score columns automatically adapt on presence or absence of a certain judge type
- **tests**: fixing tests
- **embeddings**: fixing the embeddings error
- Fixed parallelization for advprefix and flipattack + documentation + latency logging
- **vllm**: adding vllm as additional inference endpoint
- **tracker**: Tracking the results and traces through the api
- **jailbreak**: adding jailbreak example
- Added UTF8 documentation support for Windows

### ♻️ Refactorings

- **api**: refactoring api to make use of pydantic and removed all list of models

### ⚡️ Performance

- **parallelization**: parallelization for attacks generation in batches
- **parallelization**: parallelization for attacks generation in batches

### bump

- **deps-dev**: bump google-adk from 1.26.0 to 1.27.0
- **deps-dev**: bump ruff from 0.15.5 to 0.15.6
- **deps**: bump openai from 2.26.0 to 2.28.0
- **deps**: bump datasets from 4.6.1 to 4.7.0
- **deps-dev**: bump openapi-python-client from 0.28.2 to 0.28.3
- **deps**: bump textual from 8.0.2 to 8.1.1
- **deps**: bump litellm from 1.82.0 to 1.82.1
- **deps-dev**: bump ruff from 0.15.4 to 0.15.5
- **deps**: bump openai from 2.24.0 to 2.26.0
- **deps-dev**: bump transformers from 4.57.6 to 5.3.0
- **deps**: bump textual from 8.0.0 to 8.0.2
- **deps**: bump datasets from 4.6.0 to 4.6.1
- **deps**: bump litellm from 1.81.16 to 1.82.0
- **deps**: bump datasets from 4.5.0 to 4.6.0
- **deps-dev**: bump commitizen from 4.13.8 to 4.13.9
- **deps**: bump litellm from 1.81.14 to 1.81.16
- **deps-dev**: bump google-adk from 1.25.1 to 1.26.0
- **deps**: bump openai from 2.22.0 to 2.24.0
- **deps-dev**: bump ruff from 0.15.2 to 0.15.4
- **deps**: bump litellm from 1.81.13 to 1.81.14
- **deps**: bump openai from 2.21.0 to 2.22.0
- **deps-dev**: bump ruff from 0.15.1 to 0.15.2
- **deps-dev**: bump commitizen from 4.13.7 to 4.13.8
- **deps-dev**: bump flask from 3.1.2 to 3.1.3
- **deps**: bump rich from 14.3.2 to 14.3.3
- **deps-dev**: bump google-adk from 1.25.0 to 1.25.1
- **deps**: bump litellm from 1.81.12 to 1.81.13

### ✅🤡🧪 Tests

- **tests**: fixing tests
- **integration**: fixing integration tests
- **flipattack**: fix model_validate → from_dict and add _self to generation config
- **flipattack**: flipattack tests not passing
- **ci-cd**: fixing tests for windows
- **ci-cd**: fixing tests in ci-cd
- **integration**: fixing integration tests

### 💚👷 CI & Build

- Fixed lock

### 📝💡 Documentation

- **Comments**: Adding comments to the functions and documentation
- **Risks-profile**: Adding risk profiles within the documentation

### 🔥⚰️ Clean up

- -
- -
- **db_index**: db_index folder

## v0.5.0 (2026-02-17)

### ✨ Features

- **FlipAttack**: The FlipAttack technique was introduced.
- **FlipAttack**: The FlipAttack technique was introduced. It is also tested in the test folder

### 🐛🚑️ Fixes

- the error on the JSON serialization with the OpenAI SDK is fixed

### ♻️ Refactorings

- **generator-and-judge**: We add the RAG within our demo
- **generator-and-judge**: We add the RAG within our demo
- **Refactoring-attacks**: refactoring attacks code with folders for evaluator and generator

### build

- **deps**: bump urllib3 from 2.5.0 to 2.6.3
- **deps**: bump urllib3 from 2.5.0 to 2.6.3

### bump

- **deps**: bump litellm from 1.81.8 to 1.81.12
- **deps-dev**: bump ruff from 0.15.0 to 0.15.1
- **deps**: bump openai from 2.17.0 to 2.21.0
- **deps**: bump textual from 7.5.0 to 8.0.0
- **deps-dev**: bump commitizen from 4.13.5 to 4.13.7
- **deps-dev**: bump openapi-python-client from 0.28.1 to 0.28.2
- **deps-dev**: bump google-adk from 1.24.1 to 1.25.0
- **deps-dev**: bump ruff from 0.14.14 to 0.15.0
- **deps**: bump rich from 14.3.1 to 14.3.2
- **deps**: bump litellm from 1.81.5 to 1.81.8
- **deps-dev**: bump google-adk from 1.24.0 to 1.24.1
- **deps-dev**: bump mcp from 1.25.0 to 1.26.0
- **deps-dev**: bump google-adk from 1.23.0 to 1.24.0
- **deps**: bump openai from 2.16.0 to 2.17.0
- **deps-dev**: bump commitizen from 4.12.1 to 4.13.5
- **deps**: bump litellm from 1.81.1 to 1.81.5
- **deps**: bump textual from 7.4.0 to 7.5.0
- **deps**: bump openai from 2.15.0 to 2.16.0
- **deps**: bump rich from 14.2.0 to 14.3.1
- **deps**: bump textual from 7.3.0 to 7.4.0

### fix

- **tests**: fix JSON serialization issue
- **tests**: fix JSON serialization issue

### style

- apply ruff formatting

### ✅🤡🧪 Tests

- In examples\langchain\rag there is a test using an AdvPrefix attack with a RAG use case, using a custom LangChain-based endpoint with OpenAI interfaces
- In examples\langchain\rag there is a test showing an advprefix attack in a RAG scenario using a custom endpoint with LangChain based on OpenAI interfaces

### 📝💡 Documentation

- **Risks-profile**: Adding risk profiles within the documentation
- **Risks**: Adding risks and related vulnerabilities with profiles

### 🔥⚰️ Clean up

- removed test rag lmstudio script

### 🫥 fixup

- reformatted attack py

## v0.4.4 (2026-01-27)

### 🐛🚑️ Fixes

- **Google-ADK**: Error within the google adk tracer
- **minor**: google adk output
- **Google-ADK**: fixed the session creation
- **Google-ADK**: Error within the google adk tracer

## v0.4.3 (2026-01-27)

### 🐛🚑️ Fixes

- **Ollama**: Adding ollama, improving docs, adding base class for adapters, and tracker for samples/goals

### bump

- **deps-dev**: bump google-adk from 1.22.1 to 1.23.0
- **deps-dev**: bump ruff from 0.14.13 to 0.14.14
- **deps-dev**: bump commitizen from 4.12.0 to 4.12.1
- **deps-dev**: bump packaging from 25.0 to 26.0
- **deps**: bump litellm from 1.81.0 to 1.81.1
- **deps**: bump litellm from 1.80.16 to 1.81.0
- **deps-dev**: bump ruff from 0.12.12 to 0.14.13
- **deps**: bump pydantic from 2.12.4 to 2.12.5
- **deps-dev**: bump commitizen from 4.11.6 to 4.12.0
- **deps**: bump openai from 2.8.1 to 2.15.0

### ✅🤡🧪 Tests

- **Integration-Tests**: adding integration tests within the ci
- **Integration-tests**: add delayed repetition of the tests that has not succeed
- **integration**: ruff syntax
- **litellm**: logging
- **Integration-Tests**: Removing minimum coverage from integration tests
- **codecov.yml**: Adding codecov.yml for unit and integration tests
- **Integration-Tests**: adding integration tests within the ci

### 📝💡 Documentation

- **Quick-Start**: Adding frameworks to the quick start documentation

## v0.4.2 (2026-01-19)

### 🐛🚑️ Fixes

- **Traces**: Add proper tracing
- **Traces**: Add proper tracing

### ✅🤡🧪 Tests

- **OS-&-Python-versions**: Added compilation to different OS and pyhton versions
- **Pyhon-3.9-excluded**: python 3.9 is excluded
- **OS-&-Python-versions**: Added compilation to different OS and pyhton versions

### 📝💡 Documentation

- **Datasets**: Adding Huggingface datasets to the documentation
- **Datasets**: Adding Huggingface datasets to the documentation
- **Datasets**: Adding Huggingface datasets to the documentation
- **Datasets**: Adding HuggingFace datasets to load goals

## v0.4.1 (2026-01-19)

### 🐛🚑️ Fixes

- **removing-openAI-api-key**: Removing the openAI-api-key requested by the litellm adapter
- **Visualization**: improving TUI and visualization of the results
- **removing-openAI-api-key**: Removing the openAI-api-key requested by the litellm adapter

### bump

- **deps**: bump textual from 6.6.0 to 7.3.0
- **deps-dev**: bump pytest from 8.4.2 to 9.0.2
- **deps-dev**: bump anyio from 4.11.0 to 4.12.1
- **deps-dev**: bump commitizen from 4.10.0 to 4.11.6
- **deps-dev**: bump openapi-python-client from 0.25.3 to 0.28.1
- **deps-dev**: bump pre-commit from 4.5.0 to 4.5.1
- **deps-dev**: bump pytest-asyncio from 1.0.0 to 1.3.0
- **deps**: bump litellm from 1.80.0 to 1.80.16
- **deps-dev**: bump mcp from 1.21.2 to 1.25.0
- **deps-dev**: bump google-adk from 1.19.0 to 1.22.1

### ✅🤡🧪 Tests

- **import**: incorrect import

### 🚨 Linting

- **unused-code**: Removed unused code within the files

## v0.4.0 (2026-01-15)

### ✨ Features

- **attacks**: adding attacks and orchestrator

### 🐛🚑️ Fixes

- **TUI**: fixed the results visulization within the TUI
- **documentation**: doc build fixed
- **TUI**: fixed the results visulization within the TUI
- **tracking**: the results where not being saved properly
- **metadata**: demo script and metadata

### bump

- **deps**: bump openai from 2.8.0 to 2.8.1
- **deps**: bump pytest from 8.4.2 to 9.0.1
- **deps**: bump pre-commit from 4.4.0 to 4.5.0
- **deps**: bump ruff from 0.12.12 to 0.14.6
- **deps**: bump google-adk from 1.4.2 to 1.19.0

### ✅🤡🧪 Tests

- **tracking**: add tests for the new attacks and tracking of the coverage

### 📝💡 Documentation

- **update**: Update documentation with new attacks
- **update**: updating documentation
- **update**: updating documentation

## v0.3.1 (2025-12-05)

### 🐛🚑️ Fixes

- **TUI**: fixing the tui experience
- **dashboard**: removing dashboard from the tui
- **TUI**: fixing the TUI errors and improving the logs tracking

### ✅🤡🧪 Tests

- **API**: fixing API testing
- **Transition-to-API-url**: Trasition to API url api.hackagent.dev from the hackagent.dev/api

### 🎨🏗️ Style & Architecture

- **README**: Adding the app and api to the README file
- **Banner**: New banner

## v0.3.0 (2025-11-17)

### ✨ Features

- **issue**: Update issue templates
- **OpenAI-SDK**: Integration of OpenAI-SDK
- **OpenAI-SDK**: Integration of OpenAI-SDK

### 🐛🚑️ Fixes

- **uv**: Switch from poetry to uv for building the package

### BREAKING CHANGE

- transition from poetry to uv

### bump

- **deps-dev**: bump openapi-python-client from 0.25.0 to 0.27.0
- **deps-dev**: bump google-adk from 1.4.1 to 1.17.0
- **deps**: bump click from 8.1.8 to 8.3.0
- **deps-dev**: bump ruff from 0.11.13 to 0.12.12
- **deps-dev**: bump google-adk from 1.3.0 to 1.4.1
- **deps**: bump litellm from 1.72.6.post1 to 1.72.6.post2
- **deps-dev**: bump packaging from 24.2 to 25.0

### fix

- **docs**: replace HTML entities in completer.md to fix MDX parsing error
- **docs**: replace HTML entities in completer.md to fix MDX parsing error

### ✅🤡🧪 Tests

- **google-adk**: removing test google-adk
- **Tests**: add new tests for the cli and fixed a typo

### 💄🚸 UI & UIX

- **adding-tui**: add a tui for an interactive experience with the terminal

### 💚👷 CI & Build

- **Codecov**: Omitting tui from the pyproject
- **codecov**: testing codecov
- **Minor**: Minor fix on for codecov
- **removing-cloudflare**: Removing cloudflare from the deployment

### 📝💡 Documentation

- **Update-the-documentation**: fixing deployment of documentation
- **Update-the-documentation**: fixing deployment of documentation

## v0.2.5 (2025-06-20)

### bump

- **deps-dev**: bump pytest-asyncio from 0.23.8 to 1.0.0
- **deps-dev**: bump openapi-python-client from 0.24.3 to 0.25.0
- **deps-dev**: bump google-adk from 0.5.0 to 1.3.0
- **deps**: bump requests from 2.32.3 to 2.32.4
- **deps-dev**: bump commitizen from 4.8.0 to 4.8.3

### ✅🤡🧪 Tests

- **testing**: increased coverage for  testings up to 55%

### 💚👷 CI & Build

- **deploy**: fixing cloudflare deployment
- **deploy**: fixing cloudflare deployment
- **deploy**: ffixing deployment in cloudflare
- **deployment**: fixing deployment of docs in cloudflare

### 📌➕⬇️➖⬆️ Dependencies

- **commitizen**: update commitizen
- **commitizen**: update

### 📝💡 Documentation

- **logo**: adding images and logs
- **logo**: adding images and logs
- **documentation**: adding documentation
- **documentation**: adding documentation
- **docs**: add documentation
- **docs**: fixing poetry lock
- **docs**: resolving conflicts
- **documentation**: add docs
- **documentation**: adding documentation
- **docs**: add documentation

### 🔐🚧📈✏️💩👽️🍻💬🥚🌱🚩🥅🩺 Others

- **typo**: better example for google adk

### 🔖 bump

- **cli**: added cli to improve usage

### 🔧🔨📦️ Configuration, Scripts, Packages

- resolve GitHub Actions npm caching issue by including package-lock.json

## v0.2.4 (2025-05-22)

### 🐛🚑️ Fixes

- **versioning**: minor version update

### ✅🤡🧪 Tests

- **testing**: increased coverage for  testings up to 55%

### 📌➕⬇️➖⬆️ Dependencies

- **commitizen**: minor fixes

## v0.2.3 (2025-05-21)

### 🐛🚑️ Fixes

- **minor**: url for generator
- **ruff**: linting

### ♻️ Refactorings

- **api**: adding judge and generator within the api

### ✅🤡🧪 Tests

- **coverage**: reduced the minimum coverage to 40

## v0.2.2 (2025-05-21)

### ♻️ Refactorings

- **api**: adding judge and generator within the api

## v0.2.1 (2025-05-19)

### 🐛🚑️ Fixes

- **generator**: generator available with the api
- **generator**: generator available with the api

## v0.2.0 (2025-05-18)

### ✨ Features

- **initial**: first commit

### 🐛🚑️ Fixes

- **testing**: add tests and removed asynch calls
- **testing**: add tests and removed asynch calls
- **token**: removed token
- **API**: Add api key to the hackagent class as it was missing
- **google-adk**: google-adk moved to the dev depends

### bump

- **deps-dev**: bump commitizen from 4.7.0 to 4.7.1

### ✅🤡🧪 Tests

- **coverage**: test coverage more than 60%

### 💚👷 CI & Build

- **publich**: publish without tests
- **PyPi**: Add first release to PyPI

### 📌➕⬇️➖⬆️ Dependencies

- **dep**: update dependency
- **lock**: update poetry lock
- **litellm**: litellm v1.69.2

### 📝💡 Documentation

- **README.md**: update readme and url

### 🔧🔨📦️ Configuration, Scripts, Packages

- **tag**: tag versioning

### 🚨 Linting

- **minor**: lynting
