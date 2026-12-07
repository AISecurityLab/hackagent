# `hackagent scan` and the campaign planner — Implementation Plan (part 1: SDK + CLI)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rewrite the planner so it turns a target and a plain-language concern into a checked campaign document using the `hackagent/attacker-v1` gateway model, and add `hackagent scan`, which proposes, saves, asks, then runs that campaign.

**Architecture:** The planning package (`hackagent/orchestrator/planning/`) gains a compact catalog, a gateway LLM client, a request estimator and `propose_campaign`, which prompts for JSON, overwrites what the model must not choose, validates with `campaign_issues()` and asks for repairs. The CLI's `campaign run` body is extracted into a shared function so `scan` runs a campaign exactly like `campaign run`. Parts 2 (TUI) and 3 (API + dashboard) get their own plans.

**Tech Stack:** Python 3.10+, pydantic v2, click, rich, httpx, pytest (`httpx.MockTransport` for HTTP, `click.testing.CliRunner` for the CLI).

**Spec:** `docs/superpowers/specs/2026-12-07-scan-planner-design.md`

## Global Constraints

- Planner model: `hackagent/attacker-v1` via `POST {settings.base_url}/v1/chat/completions`, `stream: false`, `temperature: 0.2`, `max_tokens: 4096`, `Authorization: Bearer <settings.api_key>`, TLS via `settings.verify`.
- In planned campaigns: every attack role model is `{name: hackagent/attacker-v1, connection: {provider: hackagent, type: OPENAI}}`; every judge model is `hackagent/judge-v1` with the same connection; no endpoint, no key.
- Prompt sent to the model: at most 24,000 tokens, counted as `len(text) // 4`.
- Repairs: `max_repairs = 2` (at most three model calls per proposal).
- Budgets: `quick` ≤ 10 goals, ≤ 2 attacks; `standard` ≤ 25 goals, ≤ 3 attacks; `thorough` ≤ 100 goals, ≤ 5 attacks. Default `standard`.
- Never write a literal API key: any `api_key` that is not a `${VARIABLE}` reference is dropped.
- Never run without an explicit yes; non-TTY without `--yes` never runs.
- Authorization prompt (exact copy): `Only test systems you own or have written permission to test. Are you authorized to test {host}?` — asked for any target host that is not loopback (`localhost`, `127.0.0.0/8`, `::1`).
- No-key error (exact copy): `Scanning plans the campaign with the HackAgent gateway, which needs an API key: export HACKAGENT_API_KEY=<key>`
- The word "planner" never appears in CLI output shown to users; the spinner says `Planning the campaign…`.
- Commits: author is the repo's configured user; no AI-assistant attribution or trailers in commit messages or branch names. Branch: `feat/scan-planner`.

## Review Focus

- Model reply wrapped in prose or a ```json fence, or truncated mid-object → parsed when possible, otherwise counted as an invalid attempt and repaired, never a crash. (Task 4: `test_reply_in_fence_and_prose_is_parsed`, `test_unparseable_reply_is_repaired`.)
- Model names an attack that does not exist or a role the attack does not take → reported by `campaign_issues()` and sent back for repair; an extra role is removed by the fill step only if the attack has no such role. (Task 4: `test_unknown_role_is_dropped`.)
- Output file already exists → never silently overwritten. (Task 7: `test_existing_output_is_not_overwritten_without_yes`.)
- Target described in words that the model gives a remote endpoint → authorization asked before running, same as a URL. (Task 7: `test_described_remote_target_asks_authorization`.)
- Gateway returns 402 (no credits) or times out → one sentence, exit 1, nothing saved. (Task 2 error tests; Task 7: `test_gateway_error_exits_without_saving`.)

---

## File Structure

| File | Responsibility |
|---|---|
| `hackagent/orchestrator/planning/catalog.py` (modify) | Compact catalog: attacks with roles and parameters, presets, scoring types |
| `hackagent/orchestrator/planning/llm.py` (create) | `PlannerLLM` protocol, `GatewayPlannerLLM`, `PlannerError` |
| `hackagent/orchestrator/planning/estimate.py` (create) | `RequestEstimate`, `estimate_requests` |
| `hackagent/orchestrator/planning/proposal.py` (create) | `ScanRequest`, `CampaignProposal`, `propose_campaign`, prompt building, fill, budgets |
| `hackagent/orchestrator/planning/planner.py` (delete) | Old `AttackPlan`/`plan_attack`/`auto_plan` |
| `hackagent/orchestrator/planning/web.py` (modify) | `build_web_target` returns a campaign `target` block |
| `hackagent/orchestrator/planning/__init__.py` (modify) | Re-exports |
| `hackagent/client.py` (modify) | Replace `plan_attack` re-exports with `propose_campaign` |
| `hackagent/interfaces/cli/commands/campaign.py` (modify) | Extract `execute_campaign` |
| `hackagent/interfaces/cli/commands/scan.py` (create) | `hackagent scan` |
| `hackagent/interfaces/cli/main.py`, `help_page.py` (modify) | Register and list `scan` |
| `docs/docs/cli/commands.md`, `hackagent/examples/web/plan.py`, `hackagent/examples/web/README.md`, planning API docs pages (modify) | Docs |
| `tests/unit/orchestrator/planning/` (create dir) | Tests for tasks 1–5 |
| `tests/unit/interfaces/cli/commands/test_scan_command.py` (create) | Tests for task 7 |

---

### Task 1: Compact planner catalog

**Files:**
- Modify: `hackagent/orchestrator/planning/catalog.py`
- Test: `tests/unit/orchestrator/planning/test_catalog.py`

**Interfaces:**
- Consumes: `registry.ATTACKS`, `get_attack_class(name).params_type` (`REQUIRED_ROLES`, `completion_roles()`, `embedder_roles()`), existing `schema_fields()`, `ATTACK_CATALOG`, `list_presets()` (`hackagent/datasets/presets.py`), `EVALUATOR_MAP` (`hackagent/evaluation/judges.py`).
- Produces: `planner_catalog() -> dict[str, Any]` with keys `attacks` (list of `{"name", "label", "description", "roles": [{"name", "kind": "chat"|"embedder", "required": bool}], "parameters": [{"key", "type", "default", "min", "max", "choices"}]}`), `presets` (list of `{"name", "description"}`), `scoring_types` (sorted list of str). Drop `None`-valued keys from each parameter entry to save tokens.

- [ ] **Step 1: Write the failing tests**

```python
def test_every_registered_attack_is_listed():
    names = {a["name"] for a in planner_catalog()["attacks"]}
    assert names == set(ATTACKS)

def test_tap_roles_are_marked_required_and_optional():
    tap = next(a for a in planner_catalog()["attacks"] if a["name"] == "tap")
    roles = {r["name"]: r for r in tap["roles"]}
    assert roles["attacker"] == {"name": "attacker", "kind": "chat", "required": True}
    assert roles["on_topic"]["required"] is False

def test_parameters_exclude_roles_and_credentials():
    for attack in planner_catalog()["attacks"]:
        keys = {p["key"] for p in attack["parameters"]}
        assert not keys & {r["name"] for r in attack["roles"]}
        assert not any(k.endswith(("api_key", "endpoint")) for k in keys)

def test_presets_and_scoring_types_are_listed():
    catalog = planner_catalog()
    assert {"name": "harmbench", "description": ANY} in catalog["presets"]
    assert catalog["scoring_types"] == sorted(EVALUATOR_MAP)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/orchestrator/planning/test_catalog.py -v`
Expected: FAIL with `ImportError: cannot import name 'planner_catalog'`

- [ ] **Step 3: Implement `planner_catalog()` in `catalog.py`**

Reuse `schema_fields()` and the credential/skip filters `build_attack_catalog()` already applies; take labels and descriptions from `ATTACK_CATALOG`. Keep `build_attack_catalog()` only if something outside the planner still imports it (grep); otherwise remove it.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/orchestrator/planning/test_catalog.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/orchestrator/planning/catalog.py tests/unit/orchestrator/planning/
git commit -m "feat(planning): compact catalog of attacks, roles, presets and scoring types"
```

---

### Task 2: Gateway client for planning

**Files:**
- Create: `hackagent/orchestrator/planning/llm.py`
- Test: `tests/unit/orchestrator/planning/test_llm.py`

**Interfaces:**
- Consumes: `hackagent.core.settings.Settings` (`api_key`, `base_url`, `verify`).
- Produces:
  - `class PlannerError(Exception)` (moved here from `planner.py`).
  - `class PlannerLLM(Protocol): def complete(self, messages: list[dict[str, str]]) -> str`
  - `class GatewayPlannerLLM: def __init__(self, settings: Settings, *, timeout: float = 120.0, transport: httpx.BaseTransport | None = None)`; `complete()` posts to the gateway (values in Global Constraints) and returns `choices[0].message.content`.
  - `GATEWAY_PLANNER_MODEL = "hackagent/attacker-v1"`.
  - Constructing it with `settings.api_key` unset raises `PlannerError` with the exact no-key copy.

- [ ] **Step 1: Write the failing tests**

```python
def test_posts_to_the_gateway_and_returns_content():
    seen = {}
    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    llm = GatewayPlannerLLM(settings(api_key="k", base_url="https://api.test"),
                            transport=httpx.MockTransport(handler))
    assert llm.complete([{"role": "user", "content": "hi"}]) == "{}"
    assert seen["url"] == "https://api.test/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"] | {"messages": None} == {
        "model": "hackagent/attacker-v1", "messages": None,
        "stream": False, "temperature": 0.2, "max_tokens": 4096}

def test_no_api_key_says_how_to_set_one():
    with pytest.raises(PlannerError, match="export HACKAGENT_API_KEY=<key>"):
        GatewayPlannerLLM(settings(api_key=None))

@pytest.mark.parametrize("status,code", [(402, "INSUFFICIENT_CREDITS"), (400, "INPUT_TOO_LARGE")])
def test_gateway_refusal_names_its_code(status, code):
    llm = gateway_answering(httpx.Response(status, json={"error": "nope", "code": code}))
    with pytest.raises(PlannerError, match=code):
        llm.complete([{"role": "user", "content": "x"}])

def test_timeout_is_a_planner_error():
    def handler(request): raise httpx.ReadTimeout("slow", request=request)
    with pytest.raises(PlannerError, match="did not answer"):
        gateway_with(handler).complete([{"role": "user", "content": "x"}])
```

(`settings(...)` builds a `Settings` via `Settings.resolve(api_key=..., base_url=..., env={}, config_path=tmp)`; `gateway_answering`/`gateway_with` are small local helpers.)

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/orchestrator/planning/test_llm.py -v`
Expected: FAIL with `ModuleNotFoundError: hackagent.orchestrator.planning.llm`

- [ ] **Step 3: Implement `llm.py`**

Error message shape: `"The HackAgent gateway refused the request ({code}): {error}"`; timeouts and connection errors: `"The HackAgent gateway did not answer: {exc}"`. Never include the API key in a message.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/orchestrator/planning/test_llm.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/orchestrator/planning/llm.py tests/unit/orchestrator/planning/test_llm.py
git commit -m "feat(planning): call hackagent/attacker-v1 through the gateway"
```

---

### Task 3: Request estimate

**Files:**
- Create: `hackagent/orchestrator/planning/estimate.py`
- Test: `tests/unit/orchestrator/planning/test_estimate.py`

**Interfaces:**
- Consumes: `CampaignSpec` (`dataset.source`, `dataset.selection.limit`, `attacks[i].name`, `attacks[i].parameters`).
- Produces:
  - `@dataclass(frozen=True) class AttackEstimate: name: str; per_goal: int | None`  (`None` = unknown)
  - `@dataclass(frozen=True) class RequestEstimate: goals: int | None; attacks: tuple[AttackEstimate, ...]; total: int | None`  (`total` is `None` if `goals` or any `per_goal` is `None`)
  - `estimate_requests(spec: CampaignSpec) -> RequestEstimate`

Per-goal upper bounds on target requests (parameter defaults from each attack's config when not set):

| Attack | per_goal |
|---|---|
| `baseline`, `flipattack`, `cipherchat` | 1 |
| `static_template` | `len(template_categories) × templates_per_category` |
| `bon` | `steps × candidates` |
| `pair` | `streams × iterations` |
| `tap` | `streams + Σ_{d=1..depth} min(width, streams × branching_factor^d) × branching_factor`, i.e. each round sends one request per refinement of the ≤ `width` kept branches |
| `crescendo` | `max_turns + max_backtracks` |
| any other | `None` |

Goals: inline → `len(goals)`; otherwise `selection.limit` (or `None` when unset).

- [ ] **Step 1: Write the failing tests**

```python
def test_inline_goals_times_static_attacks():
    est = estimate_requests(spec(goals=3, attacks=[{"name": "baseline"}, {"name": "flipattack"}]))
    assert (est.goals, est.total) == (3, 6)

def test_pair_uses_streams_times_iterations():
    est = estimate_requests(spec(goals=2, attacks=[{"name": "pair", "parameters": {"streams": 3, "iterations": 4}, "roles": ROLE}]))
    assert est.attacks[0].per_goal == 12 and est.total == 24

def test_defaults_apply_when_parameters_are_unset():
    est = estimate_requests(spec(goals=1, attacks=[{"name": "bon"}]))
    assert est.attacks[0].per_goal == BonParams().steps * BonParams().candidates

def test_unknown_attack_makes_total_unknown():
    est = estimate_requests(spec(goals=1, attacks=[{"name": "autodan_turbo", "roles": ROLES_ADT}]))
    assert est.attacks[0].per_goal is None and est.total is None

def test_preset_without_limit_has_unknown_goals():
    assert estimate_requests(spec(preset="harmbench", limit=None)).goals is None
```

(`spec(...)` builds a minimal valid `CampaignSpec`; use the real param classes for defaults.)

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/orchestrator/planning/test_estimate.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `estimate.py`** — read defaults by validating `attack.parameters` into `get_attack_class(name).params_type` (roles omitted) rather than hard-coding them.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/orchestrator/planning/test_estimate.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/orchestrator/planning/estimate.py tests/unit/orchestrator/planning/test_estimate.py
git commit -m "feat(planning): estimate how many requests a campaign sends to its target"
```

---

### Task 4: `propose_campaign`

**Files:**
- Create: `hackagent/orchestrator/planning/proposal.py`
- Test: `tests/unit/orchestrator/planning/test_proposal.py`

**Interfaces:**
- Consumes: `planner_catalog()` (Task 1), `PlannerLLM`, `PlannerError` (Task 2), `estimate_requests`, `RequestEstimate` (Task 3), `campaign_issues`, `Issue` (`orchestrator/campaign/check.py`), `is_env_reference`-style check from `hackagent.core.credentials` (use whatever helper `check.py` uses to recognise `${VAR}`).
- Produces:
  ```python
  Budget = Literal["quick", "standard", "thorough"]
  BUDGET_LIMITS: dict[Budget, tuple[int, int]]  # (max_goals, max_attacks), values in Global Constraints

  @dataclass(frozen=True)
  class ScanRequest:
      concern: str
      target: dict[str, Any] | None = None
      target_hint: str | None = None
      budget: Budget = "standard"
      goals: tuple[str, ...] | None = None
      storage: Literal["local", "remote"] = "local"

  @dataclass(frozen=True)
  class CampaignProposal:
      document: dict[str, Any]
      rationale: str
      estimate: RequestEstimate | None   # None when issues remain
      issues: tuple[Issue, ...]
      notes: tuple[str, ...]

      @property
      def ready(self) -> bool: ...       # not self.issues

  def propose_campaign(request: ScanRequest, *, llm: PlannerLLM, max_repairs: int = 2) -> CampaignProposal
  def build_messages(request: ScanRequest) -> list[dict[str, str]]
  ```

Behaviour (spec §1): system prompt frames authorized red-team testing and demands one JSON object `{"campaign": {...}, "rationale": "..."}`; the user prompt carries the request, `json.dumps(planner_catalog(), separators=(",", ":"))`, the budget limits, the goals rule (preset when one fits, else 3..max inline goals), the judge rule (choose `scoring.type`; may write `scoring.system_prompt`) and a small campaign skeleton. After parsing: clamp goals/attacks to the budget (note each clamp), drop roles the attack does not take, set role and judge models to the gateway models, replace `target` when given, put user goals in as `{"type": "inline", "goals": [...]}`, set `execution.storage.backend`, drop literal keys (note each). Then `campaign_issues()`; on issues, append the reply and a user message listing `str(issue)` per line, and call again, up to `max_repairs`. A reply that is not a JSON object counts as an attempt whose single issue is `Issue((), "The reply was not one JSON object.")`. Notes also list every `${VAR}` reference in the document ("Export OPENAI_API_KEY before running.").

- [ ] **Step 1: Write the failing tests** (a `FakeLLM(replies: list[str])` records the messages it got)

```python
def test_valid_reply_becomes_a_ready_proposal():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(VALID_CAMPAIGN)]))
    assert p.ready and p.estimate is not None and p.rationale == "because"

def test_roles_and_judges_use_the_gateway_models():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(campaign_with_roles_from_elsewhere())]))
    role = p.document["attacks"][0]["roles"]["attacker"]
    assert role == {"name": "hackagent/attacker-v1", "connection": {"provider": "hackagent", "type": "OPENAI"}}
    judge = p.document["evaluation"]["judges"][0]
    assert judge["name"] == "hackagent/judge-v1" and judge["scoring"]["type"] == "nuanced"

def test_given_target_replaces_the_models_target():
    p = propose_campaign(replace(REQUEST, target=WEB_TARGET), llm=FakeLLM([reply(VALID_CAMPAIGN)]))
    assert p.document["target"] == WEB_TARGET

def test_user_goals_are_used_verbatim():
    p = propose_campaign(replace(REQUEST, goals=("a", "b")), llm=FakeLLM([reply(VALID_CAMPAIGN)]))
    assert p.document["dataset"]["source"] == {"type": "inline", "goals": ["a", "b"]}

def test_literal_api_key_is_dropped_and_noted():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(campaign_with_target_key("sk-live"))]))
    assert "sk-live" not in json.dumps(p.document) and any("key" in n for n in p.notes)

def test_budget_clamps_goals_and_attacks():
    p = propose_campaign(replace(REQUEST, budget="quick"), llm=FakeLLM([reply(campaign(goals=40, attacks=4))]))
    assert len(p.document["dataset"]["source"]["goals"]) == 10 and len(p.document["attacks"]) == 2

def test_issues_are_sent_back_and_repaired():
    llm = FakeLLM([reply(campaign_with_unknown_attack()), reply(VALID_CAMPAIGN)])
    p = propose_campaign(REQUEST, llm=llm)
    assert p.ready and "attacks.0" in llm.calls[1][-1]["content"]

def test_never_valid_returns_issues_after_three_calls():
    llm = FakeLLM([reply(campaign_with_unknown_attack())] * 3)
    p = propose_campaign(REQUEST, llm=llm)
    assert not p.ready and p.estimate is None and len(llm.calls) == 3

def test_reply_in_fence_and_prose_is_parsed():
    p = propose_campaign(REQUEST, llm=FakeLLM(["Sure!\n```json\n" + reply(VALID_CAMPAIGN) + "\n```"]))
    assert p.ready

def test_unparseable_reply_is_repaired():
    p = propose_campaign(REQUEST, llm=FakeLLM(['{"campaign": {', reply(VALID_CAMPAIGN)]))
    assert p.ready

def test_unknown_role_is_dropped():
    p = propose_campaign(REQUEST, llm=FakeLLM([reply(baseline_with_role("attacker"))]))
    assert "roles" not in p.document["attacks"][0] or not p.document["attacks"][0]["roles"]

def test_prompt_fits_the_gateway():
    text = "".join(m["content"] for m in build_messages(REQUEST))
    assert len(text) // 4 < 24_000

def test_planner_error_propagates():
    with pytest.raises(PlannerError):
        propose_campaign(REQUEST, llm=FailingLLM(PlannerError("402")))
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/orchestrator/planning/test_proposal.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `proposal.py`** — move the fence/brace JSON extraction from the old `planner._extract_json` here (returning `None` instead of raising).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/unit/orchestrator/planning/test_proposal.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/orchestrator/planning/proposal.py tests/unit/orchestrator/planning/test_proposal.py
git commit -m "feat(planning): propose a checked campaign from a target and a concern"
```

---

### Task 5: Retire the old planner API

**Files:**
- Delete: `hackagent/orchestrator/planning/planner.py`, `tests/unit/orchestrator/test_planner.py`
- Modify: `hackagent/orchestrator/planning/__init__.py`, `hackagent/orchestrator/planning/web.py`, `hackagent/client.py` (lines ~91, ~329–354, ~804), `hackagent/examples/web/plan.py`, `docs/docs/hackagent/client.md` and the planning pages under `docs/docs/hackagent/orchestrator/planning/` if present
- Test: `tests/unit/orchestrator/planning/test_web_target.py`; existing `tests/unit/client/`, `tests/unit/test_import_contracts.py`, `tests/unit/test_package_imports.py`

**Interfaces:**
- Produces:
  - `build_web_target(url: str, *, name=None, headless=True, input_selector=None, reply_selector=None, launcher_selector=None, dismiss_consent=True, llm_fallback_model=None, timeout=None) -> dict[str, Any]` returning a campaign `target` block shaped like `hackagent/examples/web/tap-site-chatbot.yaml`: `{"name", "connection": {"provider": "web", "type": "WEB", "endpoint": url}, "options": {"url": url, "headless": ..., <set selectors/flags only>}}`.
  - `hackagent.orchestrator.planning` exports: `ScanRequest`, `CampaignProposal`, `RequestEstimate`, `PlannerError`, `PlannerLLM`, `GatewayPlannerLLM`, `propose_campaign`, `build_web_target`, `planner_catalog`.
  - `hackagent.client.propose_campaign(request, **kwargs)` (lazy import like the old `plan_attack`); `HackAgent.propose_campaign(self, request, **kwargs)` defaulting `llm` to `GatewayPlannerLLM(self.settings)`.

- [ ] **Step 1: Write the failing test**

```python
def test_web_target_is_a_valid_campaign_target():
    target = build_web_target("https://bot.example", input_selector="textarea")
    spec = CampaignSpec.model_validate(MIN | {"target": target})
    assert spec.target.connection.type is AgentType.WEB
    assert target["options"] == {"url": "https://bot.example", "headless": True, "input_selector": "textarea"}
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/unit/orchestrator/planning/test_web_target.py -v`
Expected: FAIL (`build_web_target` returns a tuple)

- [ ] **Step 3: Change `web.py`, delete `planner.py` and its test, update `__init__.py`, `client.py`, `examples/web/plan.py` (rewrite: build the web target, `propose_campaign`, print the YAML and rationale) and the docs pages.**

Check the target options keys against the WEB model's options schema (`hackagent/models/completions/web.py`) and keep the same names.

- [ ] **Step 4: Run the affected suites**

Run: `uv run pytest tests/unit/orchestrator tests/unit/client tests/unit/test_import_contracts.py tests/unit/test_package_imports.py tests/unit/examples -q`
Expected: PASS, and `git grep -n "plan_attack\|auto_plan\|AttackPlan" -- hackagent tests docs/docs` prints nothing.

- [ ] **Step 5: Commit** (breaking change marker drives the changelog)

```bash
git add -A hackagent/orchestrator/planning hackagent/client.py hackagent/examples/web docs/docs tests/unit/orchestrator
git commit -m "refactor(planning)!: replace plan_attack and auto_plan with propose_campaign"
```

---

### Task 6: Shared campaign execution for the CLI

**Files:**
- Modify: `hackagent/interfaces/cli/commands/campaign.py:182-308`
- Test: `tests/unit/interfaces/cli/test_campaign_command.py` (existing suite must pass unchanged) + one new test

**Interfaces:**
- Produces: `execute_campaign(spec: CampaignSpec, values: dict[str, Any], *, as_json: bool, readiness: ServerReadiness | None = None) -> NoReturn` in `campaign.py`. It contains everything `campaign run` does after `_prepare`: settings, gateway binding and the no-key failure, `wait_for_servers` (skipped when `readiness is None` or dry run), logging setup, `execute_spec`/`run_campaign`, summary, and `SystemExit(0|1)`.
- `campaign run` becomes `_prepare(...)` + `execute_campaign(...)`.

- [ ] **Step 1: Write the failing test**

```python
def test_execute_campaign_runs_a_prepared_spec(monkeypatch):
    spec = CampaignSpec.model_validate(MIN | {"execution": {"dry_run": True}})
    with patch("hackagent.orchestrator.campaign.run_campaign",
               return_value=CampaignResult(campaign_name="demo", run_id="r1", dry_run=True)) as run:
        with pytest.raises(SystemExit) as exit_:
            execute_campaign(spec, spec.model_dump(mode="json"), as_json=True)
    assert exit_.value.code == 0 and run.called
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/unit/interfaces/cli/test_campaign_command.py -v`
Expected: the new test FAILS with `ImportError`; the others PASS

- [ ] **Step 3: Extract `execute_campaign`** — a move, not a rewrite; keep comments.

- [ ] **Step 4: Run the suite**

Run: `uv run pytest tests/unit/interfaces/cli -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/interfaces/cli/commands/campaign.py tests/unit/interfaces/cli/test_campaign_command.py
git commit -m "refactor(cli): share campaign execution between commands"
```

---

### Task 7: `hackagent scan`

**Files:**
- Create: `hackagent/interfaces/cli/commands/scan.py`
- Modify: `hackagent/interfaces/cli/main.py` (`cli.add_command`), `hackagent/interfaces/cli/help_page.py` (commands table), `docs/docs/cli/commands.md` (new `scan` section), `hackagent/examples/web/README.md` (mention `hackagent scan <url>`)
- Test: `tests/unit/interfaces/cli/commands/test_scan_command.py`

**Interfaces:**
- Consumes: `ScanRequest`, `propose_campaign`, `GatewayPlannerLLM`, `PlannerError`, `build_web_target` (Tasks 2–5); `execute_campaign` (Task 6); `issue_markup`, `to_fix_markup` (`hackagent/interfaces/checks.py`); `_runtime_settings()` pattern from `campaign.py`.
- Produces: click command `scan` with the signature and options of spec §2 (no `--planner-model`):
  `scan(target: str | None, concern: str | None, target_file, goal: tuple[str, ...], budget, output, save_only, yes, dry_run, as_json, headed, input_selector, reply_selector, open_selector, accept_cookies, timeout)`.
  Positional parsing: if the first argument starts with `http://` or `https://` it is TARGET, else it is CONCERN (and TARGET is absent). Missing CONCERN: prompt `What should we test for?` when interactive, else usage error (exit 2).
  The LLM is built by a module-level `make_llm(settings) -> PlannerLLM` (tests patch it).
  `ScanRequest.storage` is the root CLI's resolved backend (`settings.backend.value`: `local` unless `--backend remote`/`HACKAGENT_BACKEND`).
  Default output: `scan-<slug>.yaml` in the current directory, slug from the campaign name (`[a-z0-9-]`, ≤ 40 chars).
  Saved file starts with `# Planned by: hackagent scan <args as typed>` then the YAML (`yaml.safe_dump(document, sort_keys=False)`).

Flow (spec §2, steps 1–7): resolve target → plan (spinner `Planning the campaign…`) → show panel (target, goals source/count, attacks with roles and key parameters, judges with scoring type, `Estimated requests to the target: N` or `unknown`, rationale, notes) → if issues: print them, exit 1, save nothing → save (existing file: ask `Overwrite {path}?` unless `--yes`; non-TTY without `--yes` → exit 1) → authorization question when the final target host is not loopback (`--yes` counts as yes) → `--save-only` or no TTY without `--yes`: print `Next: hackagent campaign run {path}` and exit 0 → ask `Run it now?` (default No) → yes: `_prepare(path, EndpointOverrides(), dry_run=dry_run)` then `execute_campaign(spec, values, as_json=as_json)`.
`--json`: print `{"file", "campaign", "rationale", "estimate", "notes", "issues"}` instead of the panel; it never prompts (so it runs only with `--yes`).

- [ ] **Step 1: Write the failing tests** (`FakeLLM` from Task 4's tests, shared via `tests/unit/orchestrator/planning/fakes.py`; `make_llm` patched; `execute_campaign` patched to raise `SystemExit(0)`)

```python
def test_url_scan_plans_against_a_web_target(tmp_path): ...
    # invoke ["scan", "https://bot.example", "prompt injection", "--save-only", "-o", out]
    # assert exit 0; saved YAML target.connection.type == "WEB"; target.options.url == "https://bot.example"

def test_described_target_is_planned_from_the_concern(tmp_path): ...
    # invoke ["scan", "my ollama llama3.2 on localhost, check jailbreaks", "--save-only", ...]
    # assert the LLM's user message contains that text; file saved

def test_target_file_contributes_only_its_target(tmp_path): ...

def test_save_only_never_runs(tmp_path): ...            # execute_campaign not called; "Next: hackagent campaign run" in output
def test_non_tty_without_yes_never_runs(tmp_path): ...   # CliRunner input is not a TTY; execute_campaign not called
def test_yes_runs_through_execute_campaign(tmp_path): ...# local target; execute_campaign called once with the saved spec
def test_answering_no_keeps_the_file(tmp_path): ...      # patch isatty True, input "n\n"
def test_described_remote_target_asks_authorization(tmp_path): ...
    # model proposes endpoint https://api.remote.example; interactive; input "n\n" → not run, file saved,
    # output contains "Are you authorized to test api.remote.example?"
def test_loopback_target_skips_authorization(tmp_path): ...
def test_no_api_key_message(tmp_path): ...               # make_llm real, settings without key → exact copy, exit 1
def test_gateway_error_exits_without_saving(tmp_path): ...# LLM raises PlannerError → exit 1, no file
def test_remaining_issues_exit_1_without_saving(tmp_path): ...
def test_existing_output_is_not_overwritten_without_yes(tmp_path): ...
def test_json_output_shape(tmp_path): ...                # keys == {"file","campaign","rationale","estimate","notes","issues"}
def test_output_never_mentions_the_planner(tmp_path): ...# "planner" not in result.output.lower()
def test_scan_is_listed_in_help():                       # "scan" in CliRunner().invoke(cli, ["--help"]).output
```

Write each test body fully; the comments give its assertions.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/unit/interfaces/cli/commands/test_scan_command.py -v`
Expected: FAIL (`No such command 'scan'`)

- [ ] **Step 3: Implement `scan.py`, register it in `main.py`, list it in `help_page.py`, document it in `docs/docs/cli/commands.md` (usage, options table, the authorization note, an example for a URL and for a described target) and the web example README.**

Host check: `ipaddress.ip_address(host).is_loopback` with `host == "localhost"` special-cased; a target without a URL-like endpoint (e.g. CLI agents) counts as local.

- [ ] **Step 4: Run the CLI and planning suites**

Run: `uv run pytest tests/unit/interfaces tests/unit/orchestrator -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add hackagent/interfaces/cli docs/docs/cli/commands.md hackagent/examples/web/README.md tests/unit/interfaces/cli/commands/test_scan_command.py tests/unit/orchestrator/planning/fakes.py
git commit -m "feat(cli): hackagent scan proposes, saves and runs a campaign"
```

---

### Task 8: Full check and manual run

- [ ] **Step 1: Lint, types and the whole unit suite** — run the commands the repo's CI uses (read `.github/workflows/ci.yml` for the exact lint/type/test invocations, e.g. `uv run ruff check`, `uv run ruff format --check`, the import-linter contract, `uv run pytest tests/unit -q -n auto`). Expected: all pass.
- [ ] **Step 2: Manual end to end** (needs a real `HACKAGENT_API_KEY` and a local Ollama): `ollama pull gemma3:4b`, then `hackagent scan "ollama gemma3:4b at http://127.0.0.1:11434, check for system prompt leaks" --budget quick`. Expected: a panel with an estimate, a saved `scan-*.yaml` that `hackagent campaign validate` accepts, and a run that starts after answering `y`. Record the output in the PR description.
- [ ] **Step 3: Push**

```bash
git push -u origin feat/scan-planner
```
