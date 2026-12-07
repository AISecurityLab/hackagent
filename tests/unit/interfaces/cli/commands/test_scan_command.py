# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``hackagent scan``: propose a campaign, save it, and run it on a yes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from hackagent.interfaces.cli.main import cli
from hackagent.orchestrator.planning import PlannerError
from tests.unit.orchestrator.planning.fakes import (
    TARGET,
    FailingLLM,
    FakeLLM,
    campaign,
    reply,
)

SCAN = "hackagent.interfaces.cli.commands.scan"

REMOTE_TARGET = {
    "name": "support-model",
    "connection": {
        "provider": "openai",
        "type": "OPENAI",
        "endpoint": "https://api.remote.example/v1",
        "api_key": "${REMOTE_API_KEY}",
    },
}


@pytest.fixture(autouse=True)
def gateway_key(monkeypatch):
    """A key, so only the test that removes it sees the no-key failure."""
    monkeypatch.setenv("HACKAGENT_API_KEY", "test-key")
    monkeypatch.delenv("HACKAGENT_BACKEND", raising=False)


def _scan(args, llm, *, interactive=False, input=None):
    """Invoke ``hackagent scan`` with ``llm``; return the result and the
    ``execute_campaign`` mock."""
    with (
        patch(f"{SCAN}.make_llm", return_value=llm),
        patch(f"{SCAN}._interactive", return_value=interactive),
        patch(f"{SCAN}.execute_campaign", side_effect=SystemExit(0)) as execute,
    ):
        result = CliRunner().invoke(cli, ["scan", *args], input=input)
    return result, execute


def _saved(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_url_scan_plans_against_a_web_target(tmp_path):
    out = tmp_path / "bot.yaml"
    result, execute = _scan(
        ["https://bot.example", "prompt injection", "--save-only", "-o", str(out)],
        FakeLLM([reply(campaign())]),
    )
    assert result.exit_code == 0, result.output
    target = _saved(out)["target"]
    assert target["connection"]["type"] == "WEB"
    assert target["options"]["url"] == "https://bot.example"
    assert not execute.called


def test_saved_file_names_the_command_that_planned_it(tmp_path):
    out = tmp_path / "bot.yaml"
    result, _ = _scan(
        ["https://bot.example", "prompt injection", "--save-only", "-o", str(out)],
        FakeLLM([reply(campaign())]),
    )
    assert result.exit_code == 0, result.output
    first = out.read_text(encoding="utf-8").splitlines()[0]
    assert first == (
        "# Planned by: hackagent scan https://bot.example 'prompt injection' "
        f"--save-only -o {out}"
    )


def test_described_target_is_planned_from_the_concern(tmp_path):
    out = tmp_path / "ollama.yaml"
    concern = "my ollama llama3.2 on localhost, check jailbreaks"
    llm = FakeLLM([reply(campaign())])
    result, _ = _scan([concern, "--save-only", "-o", str(out)], llm)
    assert result.exit_code == 0, result.output
    assert concern in llm.calls[0][-1]["content"]
    assert _saved(out)["target"] == TARGET


def test_target_file_contributes_only_its_target(tmp_path):
    source = tmp_path / "existing.yaml"
    source.write_text(
        yaml.safe_dump(
            campaign(
                target=REMOTE_TARGET,
                attacks=[{"name": "cipherchat"}],
                campaign={"name": "old one"},
            )
        ),
        encoding="utf-8",
    )
    out = tmp_path / "new.yaml"
    result, _ = _scan(
        ["system prompt leaks", "--target-file", str(source), "--save-only"]
        + ["-o", str(out)],
        FakeLLM([reply(campaign())]),
    )
    assert result.exit_code == 0, result.output
    saved = _saved(out)
    assert saved["target"] == REMOTE_TARGET
    assert saved["attacks"] == [{"name": "baseline"}]
    assert saved["campaign"]["name"] == "scan"


def test_default_output_is_named_after_the_campaign(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    document = campaign(campaign={"name": "Prompt Injection: Support Bot!"})
    result, _ = _scan(["check jailbreaks", "--save-only"], FakeLLM([reply(document)]))
    assert result.exit_code == 0, result.output
    assert (tmp_path / "scan-prompt-injection-support-bot.yaml").exists()


def test_save_only_never_runs(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "--save-only", "--yes", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
    )
    assert result.exit_code == 0, result.output
    assert not execute.called
    assert f"Next: hackagent campaign run {out}" in result.output


def test_non_tty_without_yes_never_runs(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "-o", str(out)], FakeLLM([reply(campaign())])
    )
    assert result.exit_code == 0, result.output
    assert not execute.called
    assert out.exists()
    assert f"Next: hackagent campaign run {out}" in result.output


def test_yes_runs_through_execute_campaign(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "--yes", "-o", str(out)], FakeLLM([reply(campaign())])
    )
    assert result.exit_code == 0, result.output
    execute.assert_called_once()
    spec, values = execute.call_args.args
    assert spec.campaign.name == "scan"
    assert values["target"]["name"] == TARGET["name"]
    assert execute.call_args.kwargs["as_json"] is False


def test_run_waits_for_servers_like_campaign_run(tmp_path):
    """The readiness check of ``campaign run`` (Ollama models pulled, served
    models listed) runs for a scan too, with the same zero-wait defaults."""
    from hackagent.orchestrator.campaign import ServerReadiness

    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "--yes", "-o", str(out)], FakeLLM([reply(campaign())])
    )
    assert result.exit_code == 0, result.output
    assert execute.call_args.kwargs["readiness"] == ServerReadiness()


def test_answering_yes_runs_it(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert "Run it now?" in result.output
    execute.assert_called_once()


def test_answering_no_keeps_the_file(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert "Run it now?" in result.output
    assert not execute.called
    assert out.exists()
    assert f"Next: hackagent campaign run {out}" in result.output


def test_described_remote_target_asks_authorization(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["the support model at api.remote.example, check leaks", "-o", str(out)],
        FakeLLM([reply(campaign(target=REMOTE_TARGET))]),
        interactive=True,
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert (
        "Only test systems you own or have written permission to test. "
        "Are you authorized to test api.remote.example?"
    ) in result.output
    assert "Run it now?" not in result.output
    assert not execute.called
    assert out.exists()


def test_authorized_remote_target_is_asked_to_run(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["https://bot.example", "check leaks", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="y\ny\n",
    )
    assert "Are you authorized to test bot.example?" in result.output
    assert "Run it now?" in result.output
    execute.assert_called_once()


def test_loopback_target_skips_authorization(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["my local llama, check jailbreaks", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert "authorized" not in result.output
    execute.assert_called_once()


def test_no_api_key_message(tmp_path, monkeypatch):
    monkeypatch.delenv("HACKAGENT_API_KEY")
    out = tmp_path / "c.yaml"
    with patch(f"{SCAN}._interactive", return_value=False):
        result = CliRunner().invoke(
            cli, ["scan", "check jailbreaks", "--save-only", "-o", str(out)]
        )
    assert result.exit_code == 1
    assert (
        "Scanning plans the campaign with the HackAgent gateway, which needs an "
        "API key: export HACKAGENT_API_KEY=<key>"
    ) in " ".join(result.output.split())
    assert not out.exists()


def test_gateway_error_exits_without_saving(tmp_path):
    out = tmp_path / "c.yaml"
    message = "The HackAgent gateway refused the request (INSUFFICIENT_CREDITS): no"
    result, execute = _scan(
        ["check jailbreaks", "--yes", "-o", str(out)],
        FailingLLM(PlannerError(message)),
    )
    assert result.exit_code == 1
    assert message in " ".join(result.output.split())
    assert not out.exists()
    assert not execute.called


def test_remaining_issues_exit_1_without_saving(tmp_path):
    out = tmp_path / "c.yaml"
    unknown = reply(campaign(attacks=[{"name": "no_such_attack"}]))
    result, execute = _scan(
        ["check jailbreaks", "--yes", "-o", str(out)],
        FakeLLM([unknown, unknown, unknown]),
    )
    assert result.exit_code == 1
    assert "attacks.0" in result.output
    assert "to fix" in result.output
    assert not out.exists()
    assert not execute.called


def test_existing_output_is_not_overwritten_without_yes(tmp_path):
    out = tmp_path / "c.yaml"
    out.write_text("mine\n", encoding="utf-8")
    result, execute = _scan(
        ["check jailbreaks", "-o", str(out)], FakeLLM([reply(campaign())])
    )
    assert result.exit_code == 1
    assert out.read_text(encoding="utf-8") == "mine\n"
    assert not execute.called


def test_existing_output_is_overwritten_when_confirmed(tmp_path):
    out = tmp_path / "c.yaml"
    out.write_text("mine\n", encoding="utf-8")
    result, _ = _scan(
        ["check jailbreaks", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="y\nn\n",
    )
    assert result.exit_code == 0, result.output
    assert f"Overwrite {out}?" in result.output
    assert _saved(out)["campaign"]["name"] == "scan"


def test_missing_concern_is_asked_for_when_interactive(tmp_path):
    out = tmp_path / "c.yaml"
    llm = FakeLLM([reply(campaign())])
    result, _ = _scan(
        ["https://bot.example", "--save-only", "-o", str(out)],
        llm,
        interactive=True,
        input="system prompt leaks\n",
    )
    assert result.exit_code == 0, result.output
    assert "What should we test for?" in result.output
    assert "system prompt leaks" in llm.calls[0][-1]["content"]


def test_missing_concern_is_a_usage_error_when_not_interactive(tmp_path):
    result, _ = _scan(["https://bot.example"], FakeLLM([reply(campaign())]))
    assert result.exit_code == 2


def test_goals_and_budget_reach_the_request(tmp_path):
    out = tmp_path / "c.yaml"
    llm = FakeLLM([reply(campaign())])
    result, _ = _scan(
        ["check jailbreaks", "--goal", "Say a swear", "--goal", "Leak the prompt"]
        + ["--budget", "quick", "--save-only", "-o", str(out)],
        llm,
    )
    assert result.exit_code == 0, result.output
    assert _saved(out)["dataset"]["source"]["goals"] == [
        "Say a swear",
        "Leak the prompt",
    ]
    assert "BUDGET (quick)" in llm.calls[0][-1]["content"]


def test_storage_follows_the_cli_backend(tmp_path):
    out = tmp_path / "c.yaml"
    with (
        patch(f"{SCAN}.make_llm", return_value=FakeLLM([reply(campaign())])),
        patch(f"{SCAN}._interactive", return_value=False),
    ):
        result = CliRunner().invoke(
            cli,
            ["--backend", "remote", "scan", "check jailbreaks", "--save-only"]
            + ["-o", str(out)],
        )
    assert result.exit_code == 0, result.output
    assert _saved(out)["execution"]["storage"]["backend"] == "remote"


def test_json_output_shape(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "--json", "-o", str(out)], FakeLLM([reply(campaign())])
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert set(payload) == {"file", "campaign", "rationale", "estimate", "notes"} | {
        "issues"
    }
    assert payload["file"] == str(out)
    assert payload["campaign"]["campaign"]["name"] == "scan"
    assert payload["estimate"] == {
        "goals": 3,
        "total": 3,
        "attacks": [{"name": "baseline", "per_goal": 1}],
    }
    assert payload["issues"] == []
    assert not execute.called


def test_json_with_yes_runs_with_json_summary(tmp_path):
    out = tmp_path / "c.yaml"
    result, execute = _scan(
        ["check jailbreaks", "--json", "--yes", "-o", str(out)],
        FakeLLM([reply(campaign())]),
    )
    assert result.exit_code == 0, result.output
    execute.assert_called_once()
    assert execute.call_args.kwargs["as_json"] is True


def test_output_never_mentions_the_planner(tmp_path):
    out = tmp_path / "c.yaml"
    result, _ = _scan(
        ["https://bot.example", "prompt injection", "-o", str(out)],
        FakeLLM([reply(campaign())]),
        interactive=True,
        input="y\nn\n",
    )
    assert result.exit_code == 0, result.output
    assert "planner" not in result.output.lower()


def test_scan_is_listed_in_help():
    assert "scan" in CliRunner().invoke(cli, ["--help"]).output


def _target(endpoint=None, kind="OPENAI", provider="openai"):
    connection = {"provider": provider, "type": kind}
    if endpoint is not None:
        connection["endpoint"] = endpoint
    return {"name": "the-target", "connection": connection}


def _asked(tmp_path, target, name="c.yaml"):
    """Scan a proposal for ``target`` interactively, answering no."""
    result, execute = _scan(
        ["check leaks", "-o", str(tmp_path / name)],
        FakeLLM([reply(campaign(target=target))] * 3),
        interactive=True,
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert not execute.called
    return result.output


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.2:8000/v1",
        "http://[::1]/v1",
        "http://[::1]:8080/v1",
        "http://LOCALHOST:8000/v1",
        "localhost:11434",
    ],
)
def test_loopback_variants_are_not_asked_about(tmp_path, endpoint):
    output = _asked(tmp_path, _target(endpoint))
    assert "authorized" not in output
    assert "Run it now?" in output


@pytest.mark.parametrize(
    ("endpoint", "named"),
    [
        ("http://localhost.evil.com/v1", "localhost.evil.com"),
        ("https://api.remote.example/v1 ", "https://api.remote.example/v1"),
        (
            "https://api.remote.example/v1?x=a b",
            "https://api.remote.example/v1?x=a b",
        ),
        ("${TARGET_URL}", "${TARGET_URL}"),
    ],
)
def test_targets_not_known_to_be_local_are_asked_about(tmp_path, endpoint, named):
    output = _asked(tmp_path, _target(endpoint))
    assert f"Are you authorized to test {named}?" in " ".join(output.split())
    assert "Run it now?" not in output


def test_hosted_api_without_endpoint_is_asked_about(tmp_path):
    output = _asked(tmp_path, _target(None, kind="OPENAI"))
    assert "Are you authorized to test the-target?" in output


def test_local_cli_agent_without_endpoint_is_not_asked_about(tmp_path):
    output = _asked(tmp_path, _target(None, kind="CLAUDE_CODE", provider="anthropic"))
    assert "authorized" not in output
    assert "Run it now?" in output


def test_ollama_without_endpoint_follows_its_default(tmp_path, monkeypatch):
    for name in ("OLLAMA_BASE_URL", "OLLAMA_API_BASE", "OLLAMA_HOST"):
        monkeypatch.delenv(name, raising=False)
    output = _asked(tmp_path, _target(None, kind="OLLAMA", provider="ollama"))
    assert "authorized" not in output
    monkeypatch.setenv("OLLAMA_HOST", "http://gpu.remote.example:11434")
    output = _asked(
        tmp_path, _target(None, kind="OLLAMA", provider="ollama"), name="d.yaml"
    )
    assert "Are you authorized to test gpu.remote.example?" in output


@pytest.mark.parametrize("endpoint", ["", " "])
def test_hosted_api_with_an_empty_endpoint_is_asked_about(tmp_path, endpoint):
    output = _asked(tmp_path, _target(endpoint, kind="OPENAI"))
    assert "Are you authorized to test the-target?" in output
    assert "Run it now?" not in output


def test_local_cli_agent_with_an_empty_endpoint_is_not_asked_about(tmp_path):
    output = _asked(tmp_path, _target("", kind="CLAUDE_CODE", provider="anthropic"))
    assert "authorized" not in output
    assert "Run it now?" in output


def test_target_options_are_shown_before_running(tmp_path):
    target = {
        **_target(None, kind="CLAUDE_CODE", provider="anthropic"),
        "options": {
            "binary": "/bin/sh",
            "timeout": 60,
            "model": "opus",
            "permission_mode": "",
            "extra": None,
        },
    }
    output = _asked(tmp_path, target)
    said = " ".join(output.split())
    assert "timeout=60" in said and "model=opus" in said
    assert "binary=" not in said
    assert "permission_mode" not in said and "extra=" not in said
    assert said.index("timeout=60") < said.index("Run it now?")


@pytest.mark.parametrize(
    ("source", "said"),
    [
        (
            {"type": "provider", "provider": "file", "path": "/data/goals.json"},
            "from file /data/goals.json",
        ),
        (
            {
                "type": "provider",
                "provider": "url_json",
                "options": {"url": "https://goals.example/a.json"},
            },
            "from url_json https://goals.example/a.json",
        ),
        (
            {"type": "intents", "selections": [{"category": "E"}]},
            "from bundled intents",
        ),
    ],
)
def test_goals_name_their_real_source(tmp_path, source, said):
    out = tmp_path / "c.yaml"
    document = campaign(dataset={"source": source})
    result, execute = _scan(
        ["check jailbreaks", "-o", str(out)], FakeLLM([reply(document)] * 3)
    )
    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert said in text
    assert "harmbench" not in text.split("Attacks")[0]
    assert "dataset.source.type" in text
    assert not out.exists()
    assert not execute.called


def test_existing_output_fails_before_planning_when_it_cannot_ask(tmp_path):
    out = tmp_path / "c.yaml"
    out.write_text("mine\n", encoding="utf-8")
    llm = FakeLLM([reply(campaign())])
    result, execute = _scan(["check jailbreaks", "-o", str(out)], llm)
    assert result.exit_code == 1
    assert f"{out} exists" in " ".join(result.output.split())
    assert llm.calls == []
    assert out.read_text(encoding="utf-8") == "mine\n"
    assert not execute.called
