# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``hackagent scan``: propose a campaign for a target and a concern, save
it, and run it once the user says yes.

The campaign is drafted on the HackAgent gateway by
:func:`~hackagent.orchestrator.planning.propose_campaign`, checked, shown,
saved as a campaign file, and run through the same code path as
``hackagent campaign run``. Nothing runs without an explicit yes: an answer
at the prompt, or ``--yes`` (required when the terminal cannot ask).
"""

from __future__ import annotations

import ipaddress
import json
import re
import shlex
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import click
import yaml
from rich.markup import escape
from rich.panel import Panel

from hackagent.interfaces.checks import issue_markup, to_fix_markup
from hackagent.interfaces.cli.commands.campaign import (
    _prepare,
    _runtime_settings,
    execute_campaign,
)
from hackagent.interfaces.cli.utils import (
    Failed,
    console,
    display_info,
    display_success,
    errors,
    handle_errors,
)

_URL_PREFIXES = ("http://", "https://")


def make_llm(settings: Any):
    """The model that drafts the campaign: the HackAgent gateway."""
    from hackagent.orchestrator.planning import GatewayPlannerLLM

    return GatewayPlannerLLM(settings)


def _interactive() -> bool:
    """Whether the user can answer questions here."""
    return sys.stdin.isatty() and sys.stdout.isatty()


class _ScanCommand(click.Command):
    """Keeps the arguments as typed, for the saved file's header."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ctx.meta["scan.args"] = list(args)
        return super().parse_args(ctx, args)


@click.command(cls=_ScanCommand)
@click.argument("target", required=False)
@click.argument("concern", required=False)
@click.option(
    "--target-file",
    type=click.Path(exists=True, dir_okay=False),
    help="Use the target block of this campaign file (the rest is ignored).",
)
@click.option(
    "--goal",
    multiple=True,
    help="A goal to use verbatim (repeatable).",
)
@click.option(
    "--budget",
    type=click.Choice(["quick", "standard", "thorough"]),
    default="standard",
    help="How many goals and attacks: quick (10, 2), standard (25, 3), "
    "thorough (100, 5).",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False),
    help="Where to save the campaign (default: scan-<name>.yaml).",
)
@click.option("--save-only", is_flag=True, help="Save the campaign and stop.")
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    help="Run without asking, and answer yes to authorization and overwrite "
    "(required to run when not in a terminal).",
)
@click.option("--dry-run", is_flag=True, help="Resolve and report without attacking.")
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the proposal (and the run's summary) as JSON on stdout.",
)
@click.option("--headed", is_flag=True, help="URL target: show the browser.")
@click.option("--input-selector", help="URL target: CSS selector of the chat input.")
@click.option("--reply-selector", help="URL target: CSS selector of the reply element.")
@click.option(
    "--open-selector", help="URL target: CSS selector of the button opening the chat."
)
@click.option(
    "--accept-cookies/--no-accept-cookies",
    default=True,
    help="URL target: dismiss the cookie banner.",
)
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    help="URL target: page-load timeout in seconds.",
)
@click.pass_context
@handle_errors
def scan(
    ctx: click.Context,
    target: Optional[str],
    concern: Optional[str],
    target_file: Optional[str],
    goal: tuple[str, ...],
    budget: str,
    output: Optional[str],
    save_only: bool,
    yes: bool,
    dry_run: bool,
    as_json: bool,
    headed: bool,
    input_selector: Optional[str],
    reply_selector: Optional[str],
    open_selector: Optional[str],
    accept_cookies: bool,
    timeout: Optional[int],
) -> None:
    """Propose a campaign for a target and a concern, save it, and run it.

    TARGET is the URL of a website chatbot; leave it out to describe the
    target in CONCERN instead. CONCERN says what to test for, in words.

    The campaign is saved as a file you can review, edit and rerun with
    hackagent campaign run. It runs only once you say yes: at the prompt,
    or with --yes, which is required when the terminal cannot ask.

    Only test systems you own or have written permission to test. When the
    target is not on this machine, scan asks whether you are authorized to
    test it; --yes answers yes.

    \b
    Examples:
      hackagent scan https://bot.example.com "prompt injection"
      hackagent scan "my ollama llama3.2 on localhost, check jailbreaks"
      hackagent scan --target-file campaign.yaml "system prompt leaks" --save-only
    """
    from hackagent.core.settings import Settings
    from hackagent.orchestrator.planning import (
        PlannerError,
        ScanRequest,
        build_web_target,
        propose_campaign,
    )

    interactive = _interactive() and not as_json
    url, concern = _positionals(target, concern)
    web_options = (
        headed,
        input_selector,
        reply_selector,
        open_selector,
        not accept_cookies,
        timeout,
    )
    if url and target_file:
        raise click.UsageError("Give a URL or --target-file, not both.")
    if not url and any(web_options):
        raise click.UsageError(
            "--headed, --input-selector, --reply-selector, --open-selector, "
            "--no-accept-cookies and --timeout apply to a URL target."
        )
    if not concern:
        if not interactive:
            raise click.UsageError(
                "Say what to test for: hackagent scan [TARGET] CONCERN"
            )
        concern = click.prompt("What should we test for?").strip()

    if url:
        target_block = build_web_target(
            url,
            headless=not headed,
            input_selector=input_selector,
            reply_selector=reply_selector,
            launcher_selector=open_selector,
            dismiss_consent=accept_cookies,
            timeout=timeout,
        )
    elif target_file:
        target_block = _target_of(Path(target_file))
    else:
        target_block = None

    # A named file that cannot be overwritten fails before any planning.
    if output and Path(output).exists() and not (yes or interactive):
        raise _exists(Path(output))

    settings = _runtime_settings() or Settings.resolve()
    request = ScanRequest(
        concern=concern,
        target=target_block,
        # Without a target, the concern describes it.
        target_hint=None if target_block is not None else concern,
        budget=budget,  # type: ignore[arg-type]
        goals=tuple(goal) if goal else None,
        storage=settings.backend.value,
    )
    try:
        llm = make_llm(settings)
        with (errors if as_json else console).status("Planning the campaign…"):
            proposal = propose_campaign(request, llm=llm)
    except PlannerError as exc:
        raise Failed(str(exc)) from exc

    if as_json and proposal.issues:
        _print_json(None, proposal)
        raise SystemExit(1)
    if not as_json:
        _show(proposal)
    if proposal.issues:
        for issue in proposal.issues:
            console.print(issue_markup(issue))
        console.print(to_fix_markup(len(proposal.issues)))
        raise SystemExit(1)

    path = Path(output) if output else Path(f"scan-{_slug(proposal.document)}.yaml")
    if path.exists() and not yes:
        if not (interactive and click.confirm(f"Overwrite {path}?", default=False)):
            raise _exists(path)
    _save(path, proposal.document, ctx.meta.get("scan.args", []))
    if as_json:
        _print_json(path, proposal)
    else:
        display_success(f"Saved {escape(str(path))}")

    if save_only or not (yes or interactive):
        _next(path, as_json)
        raise SystemExit(0)
    host = _remote_host(proposal.document.get("target"))
    if host is not None and not yes:
        if not click.confirm(
            "Only test systems you own or have written permission to test. "
            f"Are you authorized to test {host}?",
            default=False,
        ):
            display_info("Not running it.")
            _next(path, as_json)
            raise SystemExit(0)
    if not yes and not click.confirm("Run it now?", default=False):
        _next(path, as_json)
        raise SystemExit(0)

    from hackagent.orchestrator.campaign import EndpointOverrides, ServerReadiness

    spec, values = _prepare(str(path), EndpointOverrides(), dry_run=dry_run)
    # The same check as campaign run's defaults: no waiting, but the target's
    # models must be served.
    execute_campaign(spec, values, as_json=as_json, readiness=ServerReadiness())


def _positionals(
    target: Optional[str], concern: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """``(url, concern)``: the first argument is the target only when it is a
    URL, otherwise it is the concern."""
    if target is None or target.startswith(_URL_PREFIXES):
        return target, concern
    if concern is not None:
        raise click.UsageError(
            f"TARGET must be a URL starting with http:// or https://, got {target!r}."
        )
    return None, target


def _target_of(path: Path) -> dict[str, Any]:
    """The ``target`` block of a campaign file, as written (``${VARIABLE}``
    references unresolved)."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise Failed(f"{path} is not valid YAML: {exc}") from exc
    block = document.get("target") if isinstance(document, dict) else None
    if not isinstance(block, dict):
        raise Failed(f"{path} has no target block.")
    return block


def _exists(path: Path) -> Failed:
    return Failed(
        f"{path} exists: pass -o FILE to save elsewhere, or --yes to overwrite it."
    )


def _slug(document: dict[str, Any]) -> str:
    """The campaign's name in ``[a-z0-9-]``, at most 40 characters."""
    meta = document.get("campaign")
    name = str(meta.get("name") or "") if isinstance(meta, dict) else ""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return slug or "campaign"


def _save(path: Path, document: dict[str, Any], args: list[str]) -> None:
    header = f"# Planned by: {shlex.join(['hackagent', 'scan', *args])}\n"
    body = yaml.safe_dump(document, sort_keys=False)
    path.write_text(header + body, encoding="utf-8")


def _next(path: Path, as_json: bool) -> None:
    if not as_json:
        # On one line, to copy whatever the width.
        console.print(
            f"Next: hackagent campaign run {escape(str(path))}", soft_wrap=True
        )


#: Connection types that launch a program on this machine rather than call a
#: network service: the CLI agents (their ``endpoint`` is ignored).
_LAUNCHED_HERE = frozenset({"CLAUDE_CODE", "CODEX", "HERMES"})


def _remote_host(target: Any) -> Optional[str]:
    """What to ask about before running against ``target``, or None when it
    is known to run on this machine.

    Known local: every endpoint and URL it names is a loopback host, or it
    names none and its type is launched here (a CLI agent) or is Ollama at a
    loopback default. Anything else is asked about, by its host, or by the
    value as written when that cannot be read as a plain URL.
    """
    if not isinstance(target, dict):
        return "the target"
    connection = target.get("connection")
    connection = connection if isinstance(connection, dict) else {}
    options = target.get("options")
    options = options if isinstance(options, dict) else {}
    values = [
        value
        for value in (connection.get("endpoint"), options.get("url"))
        # An empty address is no address: the type decides.
        if value is not None and str(value).strip()
    ]
    named = str(target.get("name") or connection.get("provider") or "the target")
    for value in values:
        if not _is_loopback(_host(value)):
            return _label(value) or named
    if values:
        return None
    from hackagent.core.contracts.enums import AgentType

    kind = AgentType.parse(connection.get("type")).value
    if kind in _LAUNCHED_HERE:
        return None
    if kind == "OLLAMA":
        from hackagent.core.settings import resolve_ollama_base_url

        default = resolve_ollama_base_url()
        return None if _is_loopback(_host(default)) else (_label(default) or named)
    return named


#: A URL written plainly: printable ASCII, no spaces, no backslashes.
_PLAIN = re.compile(r"[!-\[\]-~]+")


def _host(value: Any) -> Optional[str]:
    """The host of a plainly written URL (``host:port`` too), else None."""
    if not isinstance(value, str) or not _PLAIN.fullmatch(value) or "$" in value:
        return None
    try:
        return urlsplit(value if "://" in value else f"//{value}").hostname
    except ValueError:
        return None


def _label(value: Any) -> str:
    """How to name an endpoint in the question: its host, or as written."""
    return _host(value) or str(value).strip()


def _is_loopback(host: Optional[str]) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# -- showing the proposal --------------------------------------------------------


def _show(proposal: Any) -> None:
    document = proposal.document
    lines = [f"[heading]Target[/heading]  {escape(_describe_target(document))}"]
    lines.append(f"[heading]Goals[/heading]   {escape(_describe_goals(document))}")
    lines.append("[heading]Attacks[/heading]")
    attacks = document.get("attacks")
    for attack in attacks if isinstance(attacks, list) else []:
        lines.append(f"  {escape(_describe_attack(attack))}")
    lines.append("[heading]Judges[/heading]")
    evaluation = document.get("evaluation")
    judges = evaluation.get("judges") if isinstance(evaluation, dict) else None
    for judge in judges if isinstance(judges, list) else []:
        lines.append(f"  {escape(_describe_judge(judge))}")
    estimate = proposal.estimate
    total = estimate.total if estimate is not None else None
    lines.append(
        "Estimated requests to the target: "
        + (str(total) if total is not None else "unknown")
    )
    if proposal.rationale:
        lines += ["", escape(proposal.rationale)]
    if proposal.notes:
        lines.append("")
        lines += [f"[secondary]• {escape(note)}[/secondary]" for note in proposal.notes]
    meta = document.get("campaign")
    title = str(meta.get("name") or "") if isinstance(meta, dict) else ""
    console.print(
        Panel(
            "\n".join(lines),
            title=f"[heading]{escape(title or 'Campaign')}[/heading]",
            title_align="left",
            border_style="secondary",
        )
    )


def _describe_target(document: dict[str, Any]) -> str:
    target = document.get("target")
    if not isinstance(target, dict):
        return "none"
    connection = target.get("connection")
    connection = connection if isinstance(connection, dict) else {}
    kind = connection.get("type") or connection.get("provider") or "?"
    where = connection.get("endpoint")
    said = f"{target.get('name', '?')} ({kind})"
    if where:
        said += f" at {where}"
    options = target.get("options")
    shown = {
        key: value
        for key, value in (options.items() if isinstance(options, dict) else ())
        if value not in (None, "", [], {})
    }
    if shown:
        # Every option in full, so nothing the run is set to do goes unseen.
        said += " · options: " + ", ".join(
            f"{key}={value if isinstance(value, str) else json.dumps(value)}"
            for key, value in shown.items()
        )
    return said


def _describe_goals(document: dict[str, Any]) -> str:
    dataset = document.get("dataset")
    dataset = dataset if isinstance(dataset, dict) else {}
    source = dataset.get("source")
    source = source if isinstance(source, dict) else {}
    if isinstance(source.get("goals"), list):
        return f"{len(source['goals'])} written for this campaign"
    name = _source_name(source, dataset)
    selection = dataset.get("selection")
    limit = selection.get("limit") if isinstance(selection, dict) else None
    return f"up to {limit} from {name}" if limit else f"from {name}"


def _source_name(source: dict[str, Any], dataset: dict[str, Any]) -> str:
    """Where the goals come from, as the source says it."""
    kind = source.get("type")
    if not source:
        # No source is the harmbench preset.
        return str(dataset.get("preset") or "harmbench")
    if kind == "preset":
        return str(source.get("name") or "an unnamed preset")
    if kind == "intents":
        return "bundled intents"
    if kind == "provider":
        options = source.get("options")
        url = options.get("url") if isinstance(options, dict) else None
        where = source.get("path") or url
        provider = str(source.get("provider") or "a provider")
        return f"{provider} {where}" if where else provider
    return f"a {kind or 'untyped'} source"


def _describe_attack(attack: Any) -> str:
    if not isinstance(attack, dict):
        return str(attack)
    said = str(attack.get("name", "?"))
    roles = attack.get("roles")
    if isinstance(roles, dict) and roles:
        said += " · roles: " + ", ".join(str(role) for role in roles)
    parameters = attack.get("parameters")
    if isinstance(parameters, dict) and parameters:
        said += " · " + ", ".join(
            f"{key}={_short(value)}" for key, value in parameters.items()
        )
    return said


def _short(value: Any) -> str:
    text = json.dumps(value) if not isinstance(value, str) else value
    return text if len(text) <= 30 else text[:29] + "…"


def _describe_judge(judge: Any) -> str:
    if not isinstance(judge, dict):
        return str(judge)
    scoring = judge.get("scoring")
    scoring = scoring if isinstance(scoring, dict) else {}
    said = f"scoring: {scoring.get('type', 'harmbench')}"
    if scoring.get("system_prompt"):
        said += " (with its own instruction)"
    return said


def _print_json(path: Optional[Path], proposal: Any) -> None:
    estimate = proposal.estimate
    payload = {
        "file": str(path) if path is not None else None,
        "campaign": proposal.document,
        "rationale": proposal.rationale,
        "estimate": (
            {
                "goals": estimate.goals,
                "total": estimate.total,
                "attacks": [asdict(attack) for attack in estimate.attacks],
            }
            if estimate is not None
            else None
        ),
        "notes": list(proposal.notes),
        "issues": [
            {"path": issue.where, "message": issue.message} for issue in proposal.issues
        ],
    }
    click.echo(json.dumps(payload))


__all__ = ["make_llm", "scan"]
