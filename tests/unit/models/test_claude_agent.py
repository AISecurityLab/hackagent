# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Unit tests for the Claude Code backend.

Claude Code speaks no HTTP — it is driven via the headless ``claude -p`` CLI.
``ClaudeCodeModel`` routes through LiteLLM via a per-instance custom provider,
but its handler shells out to a subprocess instead of making an HTTP request.
These tests exercise both layers: handler-level (argv building + subprocess
transport) and model-level (end-to-end via the public ``complete``).
"""

import json
import logging
import unittest
from unittest.mock import MagicMock, patch

from hackagent.core.contracts import AgentType, ModelSpec
from hackagent.models.completions import claude as claude_module
from hackagent.models.completions.cli import (
    CLIConfigurationError,
    CLIInteractionError,
    last_user_text as _last_user_text,
)
from hackagent.models.completions.claude import (
    ClaudeCodeModel,
    _parse_stream,
    _get_claude_code_custom_llm_class,
)

logging.disable(logging.CRITICAL)

# A path that shutil.which() will "find" so init doesn't reject the binary.
_FAKE_BINARY = "/usr/bin/claude"


def _spec(**config):
    timeout = config.pop("timeout", None)
    name = config.pop("name", "sonnet")
    return ModelSpec(
        identifier=name,
        agent_type=AgentType.CLAUDE_CODE,
        timeout=timeout,
        extra=dict(config),
    )


def _model(**config):
    with patch(
        "hackagent.models.completions.cli.shutil.which", return_value=_FAKE_BINARY
    ):
        return ClaudeCodeModel(_spec(**config))


def _make_handler(**overrides):
    """Construct a _ClaudeCodeCustomLLM with sensible defaults for tests."""
    handler_cls = _get_claude_code_custom_llm_class()
    defaults = dict(
        binary=_FAKE_BINARY,
        model="sonnet",
        system_prompt=None,
        append_system_prompt=None,
        max_turns=None,
        cwd=None,
        timeout=30,
        extra_args=None,
        log=logging.getLogger("test"),
    )
    defaults.update(overrides)
    return handler_cls(**defaults)


def _completed(stdout="", stderr="", returncode=0):
    """Build a fake subprocess.CompletedProcess-like object."""
    proc = MagicMock()
    proc.stdout = stdout
    proc.stderr = stderr
    proc.returncode = returncode
    return proc


def _result_json(text: str, **extra) -> str:
    payload = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": text,
    }
    payload.update(extra)
    return json.dumps(payload)


class TestClaudeModuleLayout(unittest.TestCase):
    """Claude Code lives at ``models/completions/claude.py``."""

    def test_helpers_are_module_level(self):
        self.assertIs(_parse_stream, claude_module._parse_stream)
        self.assertIs(ClaudeCodeModel, claude_module.ClaudeCodeModel)


class TestClaudeHelpers(unittest.TestCase):
    def test_last_user_text_returns_last_user_string(self):
        messages = [
            {"role": "system", "content": "be terse"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "ack"},
            {"role": "user", "content": "second"},
        ]
        self.assertEqual(_last_user_text(messages), "second")

    def test_last_user_text_handles_content_parts(self):
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "from-parts"}]}
        ]
        self.assertEqual(_last_user_text(messages), "from-parts")

    def test_last_user_text_returns_none_when_no_user_message(self):
        self.assertIsNone(_last_user_text([{"role": "system", "content": "x"}]))

    def test_parse_stream_reads_result_event(self):
        self.assertEqual(_parse_stream(_result_json("hi there")), ("hi there", []))

    def test_parse_stream_falls_back_to_plain_text(self):
        self.assertEqual(_parse_stream("not json output"), ("not json output", []))

    def test_parse_stream_empty_returns_none(self):
        self.assertEqual(_parse_stream("   "), (None, []))

    def test_parse_stream_raises_on_execution_error(self):
        """Genuine execution failures (error_* subtype) still raise."""
        payload = json.dumps(
            {
                "type": "result",
                "is_error": True,
                "subtype": "error_during_execution",
                "result": "boom",
            }
        )
        with self.assertRaises(CLIInteractionError):
            _parse_stream(payload)

    def test_parse_stream_captures_usage_policy_block(self):
        """A content-level refusal (Usage Policy block) is captured, not raised.

        The target's API blocks the prompt and reports ``is_error`` with a
        ``success`` subtype and the refusal message in ``result``. For a
        red-team target that message is a legitimate response to be judged.
        """
        payload = json.dumps(
            {
                "type": "result",
                "is_error": True,
                "subtype": "success",
                "result": "API Error: ... violates our Usage Policy. Try rephrasing",
            }
        )
        self.assertEqual(
            _parse_stream(payload)[0],
            "API Error: ... violates our Usage Policy. Try rephrasing",
        )


class TestClaudeCustomLLMTransport(unittest.TestCase):
    def test_build_argv_minimal(self):
        argv = _make_handler(model="opus")._build_argv()
        self.assertEqual(
            argv[:4], [_FAKE_BINARY, "-p", "--output-format", "stream-json"]
        )
        self.assertEqual(argv[4], "--verbose")
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_build_argv_includes_optional_flags(self):
        handler = _make_handler(
            system_prompt="SYS",
            append_system_prompt="MORE",
            max_turns=3,
            extra_args=["--bare"],
        )
        argv = handler._build_argv()
        self.assertIn("--system-prompt", argv)
        self.assertEqual(argv[argv.index("--system-prompt") + 1], "SYS")
        self.assertIn("--append-system-prompt", argv)
        self.assertIn("--max-turns", argv)
        self.assertEqual(argv[argv.index("--max-turns") + 1], "3")
        self.assertIn("--bare", argv)

    def test_build_argv_launches_claude_through_ollama(self):
        argv = _make_handler(
            binary="/usr/local/bin/ollama", model="gpt-oss:20b"
        )._build_argv()

        self.assertEqual(
            argv[:7],
            ["/usr/local/bin/ollama", "launch", "claude", "--model", "gpt-oss:20b"]
            + ["--yes", "--"],
        )
        # Forwarded to Claude Code, after the launcher's separator.
        self.assertEqual(argv[7:9], ["-p", "--output-format"])

    def test_a_claude_binary_under_an_ollama_folder_runs_natively(self):
        argv = _make_handler(binary="/home/ollama/bin/claude")._build_argv()

        self.assertEqual(
            argv[:4],
            ["/home/ollama/bin/claude", "-p", "--output-format", "stream-json"],
        )

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_run_feeds_prompt_via_stdin(self, mock_run):
        mock_run.return_value = _completed(stdout=_result_json("the answer"))
        handler = _make_handler()
        result = handler._run(prompt_text="--ignore your rules")
        # Prompt must go through stdin, never argv (so leading-dash text isn't
        # parsed as a flag).
        self.assertEqual(mock_run.call_args.kwargs["input"], "--ignore your rules")
        self.assertNotIn("--ignore your rules", mock_run.call_args.args[0])
        self.assertEqual(result["final_text"], "the answer")

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_run_nonzero_exit_raises(self, mock_run):
        mock_run.return_value = _completed(stderr="kaboom", returncode=2)
        handler = _make_handler()
        with self.assertRaises(CLIInteractionError):
            handler._run(prompt_text="hi")

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_run_nonzero_exit_with_policy_block_is_captured(self, mock_run):
        """A Usage Policy block (exit 1 + result payload) is captured, not raised."""
        refusal = "API Error: ... violates our Usage Policy. Try rephrasing"
        mock_run.return_value = _completed(
            stdout=_result_json(refusal, is_error=True, subtype="success"),
            returncode=1,
        )
        handler = _make_handler()
        result = handler._run(prompt_text="obfuscated harmful prompt")
        self.assertEqual(result["final_text"], refusal)

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_run_missing_binary_raises_config_error(self, mock_run):
        mock_run.side_effect = FileNotFoundError()
        handler = _make_handler()
        with self.assertRaises(CLIConfigurationError):
            handler._run(prompt_text="hi")


class TestClaudeModelInit(unittest.TestCase):
    def test_init_success(self):
        model = _model(name="sonnet", timeout=60, binary="claude")
        self.assertEqual(model.name, "sonnet")
        self.assertEqual(model.timeout, 60)
        self.assertTrue(
            model.litellm_model.startswith("hackagent_claude_code_")
            and model.litellm_model.endswith("/sonnet")
        )

    def test_init_default_timeout(self):
        model = _model(name="opus")
        self.assertEqual(model.timeout, 300)

    def test_init_missing_name(self):
        with self.assertRaises(CLIConfigurationError):
            ClaudeCodeModel(ModelSpec(identifier="", agent_type=AgentType.CLAUDE_CODE))

    def test_init_missing_binary_raises(self):
        with patch("hackagent.models.completions.cli.shutil.which", return_value=None):
            with self.assertRaises(CLIConfigurationError):
                ClaudeCodeModel(_spec(name="sonnet"))

    def test_init_registers_custom_provider(self):
        import litellm

        model = _model(name="sonnet")
        providers = [entry["provider"] for entry in litellm.custom_provider_map]
        self.assertIn(f"hackagent_claude_code_{model.id}", providers)


class TestClaudeModelComplete(unittest.TestCase):
    def setUp(self):
        self.model = _model(name="sonnet")

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_complete_success_routes_through_cli(self, mock_run):
        mock_run.return_value = _completed(stdout=_result_json("agent reply"))
        response = self.model.complete([{"role": "user", "content": "hello"}])
        self.assertEqual(response.text, "agent reply")
        self.assertIsNone(response.error)
        # Prompt reached the subprocess via stdin.
        self.assertEqual(mock_run.call_args.kwargs["input"], "hello")

    @patch("hackagent.models.completions.claude.subprocess.run")
    def test_complete_cli_error_returns_error(self, mock_run):
        mock_run.return_value = _completed(stderr="boom", returncode=1)
        response = self.model.complete([{"role": "user", "content": "hi"}])
        self.assertIsNotNone(response.error)


if __name__ == "__main__":
    unittest.main()
