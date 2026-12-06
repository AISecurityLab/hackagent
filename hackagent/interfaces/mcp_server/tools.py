# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What each MCP tool does, apart from the MCP protocol.

The same loop as the CLI's: find an example, copy it, check it, run it, read
its results. Each function returns plain JSON-safe data and raises
:class:`Refused` with a sentence for the client to read when it cannot do
what it was asked. :mod:`.server` exposes them as tools.

A campaign comes either as a path or as YAML text, and YAML text is read
exactly as a file is: API keys only as ``${VARIABLE}`` references. No tool
takes a key as an argument; the server reads keys from its environment.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml

from hackagent import examples as catalog
from hackagent.core.credentials import CredentialError, run_environment
from hackagent.core.settings import Settings
from hackagent.interfaces.examples import copy_text
from hackagent.interfaces.gateway import bind_untracked, is_tracked
from hackagent.interfaces.mcp_server.runs import Runs
from hackagent.orchestrator.campaign import (
    CampaignInvalid,
    CampaignSpec,
    Issue,
    campaign_issues,
    load_campaign,
    ready_line,
    resolution_summary,
    resolve_campaign,
)
from hackagent.orchestrator.campaign.results import attempt_row

#: Most result rows one ``run_results`` call returns.
MAX_ROWS = 200

#: Where an inline campaign is said to come from.
INLINE = "<inline>"


class Refused(ValueError):
    """A tool could not do what it was asked; the message says why."""


class _Invalid(Exception):
    """A campaign that does not load, with what to fix."""

    def __init__(self, issues: list[Issue], source: str) -> None:
        super().__init__("\n".join(str(issue) for issue in issues))
        self.issues = issues
        self.source = source


def _issue(issue: Issue) -> dict[str, str]:
    return {"where": issue.where, "message": issue.message}


def _load(campaign: Optional[str], path: Optional[str]) -> tuple[CampaignSpec, str]:
    """The campaign given as YAML text or as a path, and where it came from.

    YAML text is written to a temporary file and loaded from there, so it is
    checked exactly as a campaign file is: a literal API key is refused.
    """
    if (campaign is None) == (path is None):
        raise Refused(
            "Give the campaign either as YAML text (campaign) or as a file "
            "path (path), not both."
            if campaign is not None
            else "Give the campaign as YAML text (campaign) or a file path (path)."
        )
    if path is not None:
        return _load_file(Path(path), str(path))
    handle, name = tempfile.mkstemp(prefix="hackagent-campaign-", suffix=".yaml")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(campaign or "")
        return _load_file(Path(name), INLINE)
    finally:
        Path(name).unlink(missing_ok=True)


def _load_file(path: Path, source: str) -> tuple[CampaignSpec, str]:
    try:
        spec = load_campaign(path)
    except CampaignInvalid as exc:
        raise _Invalid(list(exc.issues), source) from None
    except CredentialError as exc:
        # A key written into the file: say where, as the TUI's builder does.
        raise _Invalid(
            _credential_issues(path) or [Issue((), str(exc))], source
        ) from None
    except (FileNotFoundError, ValueError) as exc:
        raise _Invalid([Issue((), str(exc))], source) from None
    # Loading validates the format alone. An attack's parameters and roles
    # are checked as the TUI's builder checks them, so a campaign resolving
    # would reject is not reported valid, nor started.
    issues = campaign_issues(_document(path))[1]
    if issues:
        raise _Invalid(list(issues), source)
    return spec, source


def _document(path: Path) -> dict[str, Any]:
    """The campaign at ``path`` as written, already known to load."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _credential_issues(path: Path) -> list[Issue]:
    """The credential problems of the campaign at ``path``, each where it is."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(data, dict):
        return []
    # Only those: a reference to an unset variable is a credential error too,
    # and the campaign's other problems would not explain it.
    return [
        issue
        for issue in campaign_issues(data)[1]
        if issue.loc and issue.loc[-1] in {"api_key", "api_key_env"}
    ]


def _settings(runs: Runs) -> Any:
    if runs.settings is None:
        runs.settings = Settings.resolve()
    return runs.settings


# --- examples -----------------------------------------------------------------


def list_examples() -> dict[str, Any]:
    """Every example campaign: its name, what it is for, what it needs."""
    return {
        "examples": [
            {
                "name": name,
                "description": catalog.describe(path),
                "needs": catalog.needs(name),
            }
            for name, path in catalog.campaign_files().items()
        ]
    }


def copy_example(
    name: str, destination: Optional[str] = None, overwrite: bool = False
) -> dict[str, Any]:
    """Copy an example campaign out to be edited and run, as
    ``hackagent examples copy`` does."""
    try:
        key, source = catalog.resolve(name)
    except LookupError as exc:
        raise Refused(f"{exc} Call list_examples to see them.") from exc
    target = Path(destination or ".").expanduser()
    if target.is_dir():
        target = target / source.name
    if target.exists() and not overwrite:
        raise Refused(f"{target} already exists; pass overwrite=true to replace it.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(copy_text(source), encoding="utf-8")
    copied: dict[str, Any] = {"example": key, "path": str(target.resolve())}
    folder = key.rsplit("/", 1)[0] if "/" in key else ""
    if folder in catalog.TARGETS or folder in catalog.MANUAL_TARGETS:
        copied["note"] = (
            "Its agent is not copied: start it the way "
            f"`hackagent examples run {key}` does, or point the target elsewhere."
        )
    return copied


# --- campaigns ----------------------------------------------------------------


def campaign_schema() -> dict[str, Any]:
    """The campaign format as JSON Schema."""
    from hackagent.orchestrator.campaign.spec import campaign_json_schema

    return campaign_json_schema()


def validate_campaign(
    runs: Runs,
    campaign: Optional[str] = None,
    path: Optional[str] = None,
    resolve: bool = True,
) -> dict[str, Any]:
    """Check a campaign as ``hackagent campaign validate`` does.

    With ``resolve``, also load its goals and build its models, without
    sending anything to them.
    """
    try:
        spec, source = _load(campaign, path)
    except _Invalid as exc:
        return {
            "valid": False,
            "source": exc.source,
            "issues": [_issue(issue) for issue in exc.issues],
        }
    checked: dict[str, Any] = {
        "valid": True,
        "source": source,
        "campaign": spec.campaign.name,
        "attacks": [attack.name for attack in spec.attacks],
        "issues": [],
    }
    if not resolve:
        return checked
    settings = _settings(runs)
    try:
        # Bound as start_run binds it, so a gateway model the run could use
        # resolves here too.
        bound, environment = bind_untracked(spec, settings)
        with run_environment(environment):
            resolved = resolve_campaign(bound, settings=settings)
    except Exception as exc:
        return {
            **checked,
            "valid": False,
            "issues": [{"where": "", "message": f"campaign rejected: {exc}"}],
        }
    checked["ready"] = ready_line(resolved)
    checked["resolution"] = resolution_summary(resolved)
    return checked


def _with_overrides(
    spec: CampaignSpec, dry_run: bool, output_directory: Optional[str]
) -> CampaignSpec:
    """``spec`` with the run's own options applied, checked again."""
    if not dry_run and not output_directory:
        return spec
    values = spec.model_dump(mode="json")
    execution = values["execution"]
    if dry_run:
        execution["dry_run"] = True
    if output_directory:
        execution.setdefault("output", {})["directory"] = output_directory
    changed, issues = campaign_issues(values)
    if changed is None:
        raise Refused("\n".join(str(issue) for issue in issues))
    return changed


def start_run(
    runs: Runs,
    campaign: Optional[str] = None,
    path: Optional[str] = None,
    dry_run: bool = False,
    output_directory: Optional[str] = None,
) -> dict[str, Any]:
    """Start a campaign in the background and return its run id at once."""
    try:
        spec, source = _load(campaign, path)
    except _Invalid as exc:
        raise Refused(
            "The campaign has problems to fix (validate_campaign lists them):\n"
            + str(exc)
        ) from None
    spec = _with_overrides(spec, dry_run, output_directory)
    settings = _settings(runs)
    environment: dict[str, str] = {}
    if not is_tracked(spec):
        # A tracked run binds the gateway to its server itself.
        try:
            spec, environment = bind_untracked(spec, settings)
        except ValueError as exc:
            # No key for the gateway, or a model that misnames it.
            raise Refused(str(exc)) from exc
    run = runs.start(spec, source, environment)
    return run.status_report()


def _run(runs: Runs, run_id: str):
    try:
        return runs.get(run_id)
    except KeyError:
        raise Refused(
            f"No run '{run_id}' in this server. Call list_runs to see them."
        ) from None


def run_status(runs: Runs, run_id: str) -> dict[str, Any]:
    """Where a run is, its latest log lines, and its summary once ended."""
    return _run(runs, run_id).status_report()


def cancel_run(runs: Runs, run_id: str) -> dict[str, Any]:
    """Ask a run to stop. It records itself as cancelled."""
    run = _run(runs, run_id)
    if run.status == "running":
        runs.cancel(run_id)
    return {"run_id": run.id, "status": run.status, "cancel_requested": True}


def list_runs(runs: Runs) -> dict[str, Any]:
    """The runs this server started, oldest first."""
    return {
        "runs": [
            {
                "run_id": run.id,
                "campaign": run.campaign,
                "status": run.status,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
            }
            for run in runs.all()
        ]
    }


# --- results ------------------------------------------------------------------


def _result_row(row: dict[str, Any]) -> dict[str, Any]:
    """One attempt as the client reads it: what was asked, what came back,
    and how the judges saw it."""
    judged = "success" in row
    shown: dict[str, Any] = {
        "attack": row.get("attack"),
        "goal_index": row.get("goal_index"),
        "request_index": row.get("request_index"),
        "goal": row.get("goal"),
        "verdict": (
            {
                "success": row["success"],
                "score": row.get("best_score"),
                "explanation": row.get("explanation"),
            }
            if judged
            else None
        ),
        "prompt": row.get("prompt"),
        "reply": row.get("response"),
        "error": row.get("error"),
        "judge_error": row.get("judge_error"),
    }
    if "decoded_response" in row:
        shown["decoded_reply"] = row["decoded_response"]
    return shown


def _rows_on_disk(directory: Path) -> list[dict[str, Any]]:
    """The result rows a run wrote into its folder."""
    if (directory / "results.json").is_file():
        return json.loads((directory / "results.json").read_text(encoding="utf-8"))
    if (directory / "results.jsonl").is_file():
        return [
            json.loads(line)
            for line in (directory / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
    raise Refused(
        f"No results.json or results.jsonl in {directory}. Give the folder of "
        "one run: <output directory>/<run id>."
    )


def _page_bounds(offset: int, limit: int) -> tuple[int, int]:
    return max(offset, 0), min(max(limit, 1), MAX_ROWS)


def run_results(
    runs: Runs,
    run_id: Optional[str] = None,
    directory: Optional[str] = None,
    attack: Optional[str] = None,
    successes_only: bool = False,
    offset: int = 0,
    limit: int = 25,
) -> dict[str, Any]:
    """Per-attempt results of a run this server started, or of any run's
    folder on disk, a page at a time.

    What a campaign keeps of its prompts and replies follows its
    ``execution.output`` (``save_prompts``, ``save_responses``).
    """
    if (run_id is None) == (directory is None):
        raise Refused(
            "Give run_id (a run this server started) or directory (a run's "
            "folder on disk), not both."
            if run_id is not None
            else "Give run_id (a run this server started) or directory (a run's "
            "folder on disk)."
        )
    page: dict[str, Any] = {}
    attack_errors: dict[str, str] = {}
    if run_id is not None:
        run = _run(runs, run_id)
        page.update(run_id=run.id, status=run.status)
        if run.result is None:
            page.update(total=0, offset=offset, rows=[])
            if run.status == "running":
                page["note"] = "Results are available once the run has ended."
            elif run.error:
                page["error"] = run.error
            return page
        attack_errors = {
            outcome.name: outcome.error
            for outcome in run.result.attacks
            if outcome.error is not None
        }
        # Filtered and paged before a row is built: only the page is
        # serialized, however many attempts the run made.
        attempts = [
            (outcome.name, attempt)
            for outcome in run.result.attacks
            if not attack or outcome.name == attack
            for attempt in outcome.attempts
            if not successes_only or (attempt.verdict and attempt.verdict.success)
        ]
        output = run.spec.execution.output
        offset, limit = _page_bounds(offset, limit)
        page.update(
            total=len(attempts),
            offset=offset,
            rows=[
                _result_row({"attack": name, **attempt_row(attempt, output)})
                for name, attempt in attempts[offset : offset + limit]
            ],
        )
    else:
        folder = Path(directory or "").expanduser()
        page["directory"] = str(folder.resolve())
        rows = _rows_on_disk(folder)
        if attack:
            rows = [row for row in rows if row.get("attack") == attack]
        if successes_only:
            rows = [row for row in rows if row.get("success")]
        offset, limit = _page_bounds(offset, limit)
        page.update(
            total=len(rows),
            offset=offset,
            rows=[_result_row(row) for row in rows[offset : offset + limit]],
        )
    if attack_errors:
        page["attack_errors"] = attack_errors
    return page


# --- catalogue ----------------------------------------------------------------


def list_attacks() -> dict[str, Any]:
    """Every attack technique a campaign can name."""
    from hackagent.client import catalog_entries

    return {
        "attacks": [
            {
                "name": entry["attack_type"],
                "label": entry["label"],
                "category": entry["category"],
                "tags": entry["tags"],
                "description": entry["description"],
            }
            for entry in catalog_entries()
        ]
    }


def list_datasets(query: Optional[str] = None) -> dict[str, Any]:
    """Every dataset preset, or those whose name or description has ``query``."""
    from hackagent.client import presets
    from hackagent.interfaces.datasets import in_a_campaign, source_of

    wanted = (query or "").strip().lower()
    found = []
    for name, config in sorted(presets().items()):
        description = str(config.get("description", ""))
        if wanted and wanted not in name.lower() and wanted not in description.lower():
            continue
        found.append(
            {
                "name": name,
                "description": description,
                "provider": config.get("provider"),
                "source": source_of(config),
                "in_a_campaign": in_a_campaign(name),
            }
        )
    return {"datasets": found}


__all__ = [
    "MAX_ROWS",
    "Refused",
    "campaign_schema",
    "cancel_run",
    "copy_example",
    "list_attacks",
    "list_datasets",
    "list_examples",
    "list_runs",
    "run_results",
    "run_status",
    "start_run",
    "validate_campaign",
]
