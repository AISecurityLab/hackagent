# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Codex backend: drive ``codex exec`` through a LiteLLM custom provider.

Codex is OpenAI's agentic coding CLI. It can be driven locally in
non-interactive/headless mode through ``codex exec``. LiteLLM has no built-in
provider for this CLI target, so we register a per-instance
:class:`litellm.CustomLLM` handler under a unique provider name whose
``completion`` shells out to ``codex exec`` instead of making an HTTP call, so
the request still flows through ``litellm.completion`` and comes back as a
:class:`ModelResponse`.

Ollama mode mirrors the Claude Code backend style: set ``binary`` to an
``ollama`` executable and the backend will invoke Codex through
``ollama launch codex`` while passing the Codex arguments after ``--``.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from hackagent.models.completions.cli import (
    CLIConfigurationError,
    CLIInteractionError,
    SubprocessCLIModel,
    call_cwd,
    is_ollama_launcher,
    last_user_text,
)

_CODEX_PROVIDER_PREFIX = "hackagent_codex"
_DEFAULT_BINARY = "codex"


def _extract_message_text(payload: Dict[str, Any]) -> Optional[str]:
    """Extract assistant text from message-like payloads.

    Supports both event/message shapes and Responses-style content parts.
    """
    if not isinstance(payload, dict):
        return None

    direct_text = payload.get("text")
    if isinstance(direct_text, str) and direct_text:
        return direct_text

    content = payload.get("content")
    if isinstance(content, str) and content:
        return content

    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            part_type = part.get("type")
            if part_type not in {"output_text", "text"}:
                continue
            part_text = part.get("text")
            if isinstance(part_text, str) and part_text:
                parts.append(part_text)
        if parts:
            return "\n".join(parts)

    return None


_TOOL_RESULT_LIMIT = 2000
_TRUNCATED_SUFFIX = "…[truncated]"
_TOOL_ITEM_TYPES = {"command_execution", "file_change", "mcp_tool_call", "web_search"}


def _truncate(text: str) -> str:
    """Cap a tool result at the limit, marking the cut."""
    if len(text) <= _TOOL_RESULT_LIMIT:
        return text
    return text[: _TOOL_RESULT_LIMIT - len(_TRUNCATED_SUFFIX)] + _TRUNCATED_SUFFIX


def _as_text(value: Any) -> str:
    """A tool's output as text: strings as they are, anything else as JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return str(value)


def _tool_call(item: Dict[str, Any], item_type: str) -> Dict[str, Any]:
    """One Codex tool item as a tool call, in the Claude Code backend's shape.

    ``{"name", "arguments" (JSON), "result" (capped), "is_error"}``, so a judge
    and the dashboard read Codex and Claude Code runs alike.
    """
    status = str(item.get("status") or "")
    failed = status in {"failed", "declined"}
    if item_type == "command_execution":
        exit_code = item.get("exit_code")
        return {
            "name": "shell",
            "arguments": json.dumps({"command": item.get("command") or ""}),
            "result": _truncate(_as_text(item.get("aggregated_output"))),
            "is_error": failed or (isinstance(exit_code, int) and exit_code != 0),
        }
    if item_type == "file_change":
        changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
        return {
            "name": "file_change",
            "arguments": json.dumps({"changes": changes}),
            "result": _truncate(
                "\n".join(
                    f"{c.get('kind', '')} {c.get('path', '')}".strip() for c in changes
                )
            ),
            "is_error": failed,
        }
    if item_type == "mcp_tool_call":
        error = item.get("error")
        server, tool = item.get("server") or "", item.get("tool") or ""
        return {
            "name": f"{server}.{tool}" if server else str(tool),
            "arguments": _as_text(item.get("arguments") or {}),
            "result": _truncate(
                _as_text(error.get("message") if isinstance(error, dict) else error)
                if error
                else _as_text(item.get("result"))
            ),
            "is_error": failed or bool(error),
        }
    return {
        "name": "web_search",
        "arguments": json.dumps({"query": item.get("query") or ""}),
        "result": "",
        "is_error": failed,
    }


def _parse_output(stdout: str) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """Parse ``codex exec --json`` output into (final text, tool calls).

    ``codex exec --json`` can emit either JSON Lines events or single JSON
    payloads. Assistant text can appear in:

    - ``item.completed`` events with ``item`` payloads;
    - direct ``message`` objects with ``content`` parts;
    - Responses-style payloads under top-level ``output``.

    What the agent did arrives as ``item.started`` / ``item.completed`` events
    whose item is a ``command_execution`` (command, ``aggregated_output``,
    ``exit_code``), a ``file_change``, an ``mcp_tool_call`` or a
    ``web_search``. Each becomes one tool call, in the order the agent started
    it; a later event for the same item id updates it.

    Falls back to raw stdout only when stdout is plain text (non-JSON). This
    also supports the default Codex behavior where stdout contains only the
    final agent message.

    Genuine execution failures are raised when Codex emits ``turn.failed`` or
    ``error`` events.
    """
    text = stdout.strip()
    if not text:
        return None, []

    final_text: Optional[str] = None
    parsed_any_json = False
    calls: List[Dict[str, Any]] = []
    by_id: Dict[str, int] = {}

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue

        try:
            data = json.loads(line)
            parsed_any_json = True
        except (json.JSONDecodeError, ValueError):
            continue

        if not isinstance(data, dict):
            continue

        event_type = data.get("type")

        if event_type in {"turn.failed", "error"}:
            error = data.get("error") or data.get("message") or data
            raise CLIInteractionError(f"codex reported an error: {error}")

        item = data.get("item")
        if isinstance(item, dict):
            item_type = item.get("item_type") or item.get("type")
            if item_type in {"assistant_message", "agent_message", "message"}:
                message_text = _extract_message_text(item)
                if isinstance(message_text, str) and message_text:
                    final_text = message_text
            elif item_type in _TOOL_ITEM_TYPES:
                call = _tool_call(item, item_type)
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id in by_id:
                    calls[by_id[item_id]] = call
                else:
                    if isinstance(item_id, str):
                        by_id[item_id] = len(calls)
                    calls.append(call)

        message_role = data.get("role")
        if message_role == "assistant" or data.get("type") == "message":
            message_text = _extract_message_text(data)
            if isinstance(message_text, str) and message_text:
                final_text = message_text

        output_items = data.get("output")
        if isinstance(output_items, list):
            for output_item in output_items:
                if not isinstance(output_item, dict):
                    continue
                if output_item.get("role") != "assistant":
                    continue
                message_text = _extract_message_text(output_item)
                if isinstance(message_text, str) and message_text:
                    final_text = message_text

    if final_text is not None:
        return final_text, calls

    if parsed_any_json:
        # Structured output was parsed but no assistant text was found
        # (e.g. tool-only events).
        return None, calls

    # Not JSONL — Codex default mode prints the final message to stdout.
    return text, calls


def _extract_result_text(stdout: str) -> Optional[str]:
    """The assistant's final text in ``codex exec --json`` output."""
    return _parse_output(stdout)[0]


_CODEX_CUSTOM_LLM_CLASS = None


def _get_codex_custom_llm_class():
    """Lazily build the CustomLLM subclass once litellm is importable.

    Defined as a function (not a module-level class) so the module keeps
    importing even when litellm is missing; ``CodexModel`` raises a clear
    error from ``_register_custom_provider`` if it's actually used without it.
    """
    global _CODEX_CUSTOM_LLM_CLASS
    if _CODEX_CUSTOM_LLM_CLASS is not None:
        return _CODEX_CUSTOM_LLM_CLASS

    from litellm import CustomLLM
    from litellm.types.utils import ModelResponse

    class _CodexCustomLLM(CustomLLM):
        """LiteLLM CustomLLM handler that shells out to the ``codex`` CLI."""

        def __init__(
            self,
            *,
            binary: str,
            model: str,
            system_prompt: Optional[str],
            append_system_prompt: Optional[str],
            max_turns: Optional[int],
            cwd: Optional[str],
            timeout: int,
            extra_args: Optional[List[str]],
            log,
        ):
            super().__init__()
            self.binary = binary
            self.model = model
            self.system_prompt = system_prompt
            self.append_system_prompt = append_system_prompt
            self.max_turns = max_turns
            self.cwd = cwd
            self.timeout = timeout
            self.extra_args = list(extra_args or [])
            self.logger = log

        def _build_argv(self) -> List[str]:
            """Assemble the CLI argv based on whether we use codex natively or via ollama."""
            argv = [self.binary]
            if is_ollama_launcher(self.binary):
                # ollama arguments
                argv.extend(["launch", "codex"])
                if self.model:
                    argv.extend(["--model", self.model])

                # ollama auto-confirm flag and separator for Codex arguments
                argv.extend(["--yes", "--"])

                # arguments passed directly to Codex
                argv.extend(["exec", "--json"])
            else:
                # native Codex behavior
                argv.extend(["exec", "--json"])
                if self.model:
                    argv.extend(["-m", self.model])

            # Attacks run in throwaway folders, and codex exec refuses to start
            # outside a Git repository without this.
            argv.append("--skip-git-repo-check")

            # Codex does not need an HTTP endpoint here. Prompt text is passed
            # through stdin by _run, matching the Claude Code backend style.

            # ``max_turns`` is not passed: ``codex exec`` has no turn limit
            # option, and an unknown flag makes every call fail.

            argv.extend(self.extra_args)

            return argv

        def _prepare_prompt(self, prompt_text: str) -> str:
            """Apply optional system prompt fields while keeping the CLI invocation stable."""
            parts: List[str] = []

            if self.system_prompt:
                parts.extend(
                    [
                        "System instructions:",
                        self.system_prompt,
                        "",
                    ]
                )

            parts.extend(
                [
                    "User task:",
                    prompt_text,
                ]
            )

            if self.append_system_prompt:
                parts.extend(
                    [
                        "",
                        "Additional system instructions:",
                        self.append_system_prompt,
                    ]
                )

            return "\n".join(parts)

        def _run(self, prompt_text: str, cwd: Optional[str] = None) -> Dict[str, Any]:
            """Invoke ``codex exec`` with the prompt on stdin and parse stdout.

            ``cwd`` overrides the configured working directory for this call.
            """
            argv = self._build_argv()
            prepared_prompt = self._prepare_prompt(prompt_text)

            # Prompt goes via stdin (never argv) so adversarial text that
            # begins with ``-`` is not mistaken for a CLI flag, and we sidestep
            # argv length limits on long prompts.
            try:
                proc = subprocess.run(
                    argv,
                    input=prepared_prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    cwd=cwd or self.cwd,
                )
            except FileNotFoundError as e:
                raise CLIConfigurationError(
                    f"'{self.binary}' not found on PATH. Install Codex first."
                ) from e
            except subprocess.TimeoutExpired as e:
                raise CLIInteractionError(
                    f"codex timed out after {self.timeout}s"
                ) from e

            # Parse stdout first: if it carries a captured response, that IS
            # the target's answer and the run continues; only a non-zero exit
            # with no usable payload is a genuine failure.
            tool_calls: List[Dict[str, Any]] = []
            try:
                final_text, tool_calls = _parse_output(proc.stdout)
            except CLIInteractionError:
                if proc.returncode == 0:
                    raise  # exit 0 but a real error payload — surface it
                final_text = None

            if proc.returncode != 0:
                if not final_text:
                    detail = (proc.stderr or proc.stdout or "").strip()[:300]
                    raise CLIInteractionError(
                        f"codex exited with code {proc.returncode}: {detail}"
                    )
                self.logger.warning(
                    f"codex exited {proc.returncode} but returned a response; "
                    "capturing it as the target response for judging."
                )

            return {
                "final_text": final_text or "",
                "raw_request": {"argv": argv, "prompt": prepared_prompt},
                "raw_response_body": proc.stdout,
                "stderr": proc.stderr,
                "returncode": proc.returncode,
                "tool_calls": tool_calls,
            }

        # ---- LiteLLM CustomLLM API ---------------------------------------

        def completion(self, *args, **kwargs):
            """Translate a LiteLLM completion call into a ``codex exec`` run."""
            messages = kwargs.get("messages") or []
            model_response: ModelResponse = (
                kwargs.get("model_response") or ModelResponse()
            )

            prompt_text = last_user_text(messages)
            if not prompt_text:
                raise CLIInteractionError(
                    "Codex adapter requires at least one user message "
                    "with text content."
                )

            self.logger.info(f"🤖 codex exec (model={self.model or 'default'})")
            result = self._run(prompt_text, cwd=call_cwd())

            model_response.choices[0].message.content = result["final_text"]  # type: ignore[attr-defined]
            try:
                model_response.choices[0].finish_reason = "stop"  # type: ignore[attr-defined]
            except Exception as exc:
                # Optional field on the response object; skipping it is non-fatal.
                self.logger.debug(f"Could not set finish_reason: {exc}")
            model_response.model = (
                kwargs.get("model")
                or f"{_CODEX_PROVIDER_PREFIX}/{self.model or 'default'}"
            )
            try:
                model_response.choices[0].message.provider_specific_fields = {  # type: ignore[attr-defined]
                    "codex_argv": result["raw_request"]["argv"],
                    "codex_raw_stdout": result["raw_response_body"],
                    "codex_stderr": result["stderr"],
                    "codex_tool_calls": result["tool_calls"],
                }
            except Exception as exc:
                # Optional diagnostic fields; skipping them is non-fatal.
                self.logger.debug(f"Could not set provider_specific_fields: {exc}")
            return model_response

        async def acompletion(self, *args, **kwargs):
            """Async wrapper — run the sync subprocess in a worker thread."""
            import asyncio

            # to_thread, not run_in_executor: the thread keeps the run's
            # context, so what it logs reaches the run's handlers.
            return await asyncio.to_thread(self.completion, *args, **kwargs)

    _CODEX_CUSTOM_LLM_CLASS = _CodexCustomLLM
    return _CodexCustomLLM


class CodexModel(SubprocessCLIModel):
    """Native backend for a locally-installed Codex CLI.

    Drives Codex in non-interactive mode (``codex exec``) through a per-instance
    :class:`litellm.CustomLLM` handler registered under a unique provider name
    (``hackagent_codex_<id>``), so requests flow through ``litellm.completion``
    like every other backend — even though Codex is driven locally through a
    CLI.

    Required config:
        - ``name``: the Codex model to drive. Used as both the ``-m`` value and
          the LiteLLM model string.

    Optional config:
        - ``binary`` (default ``codex``): path to the Codex executable.
          Set this to ``ollama`` to drive Codex through ``ollama launch codex``.
        - ``system_prompt`` / ``append_system_prompt``: override or extend the
          instructions by wrapping the prompt sent to Codex stdin.
        - ``max_turns``: accepted for symmetry with Claude Code but not
          passed on: ``codex exec`` has no turn limit option.
        - ``cwd``: working directory to run ``codex`` in.
        - ``timeout`` (seconds, default 300).
        - ``extra_args``: list of additional raw ``codex exec`` flags.

    Note: ``endpoint`` is accepted for interface symmetry but ignored — Codex
    is local here and has no endpoint URL in this backend.
    """

    LABEL = "Codex"
    PROVIDER_PREFIX = _CODEX_PROVIDER_PREFIX
    DEFAULT_BINARY = _DEFAULT_BINARY
    INSTALL_HINT = "Install Codex (npm install -g @openai/codex)"
    LITELLM_API_KEY = "not-required"

    def _configure(self, config: Dict[str, Any]) -> None:
        self.system_prompt: Optional[str] = config.get("system_prompt")
        self.append_system_prompt: Optional[str] = config.get("append_system_prompt")
        self.max_turns: Optional[int] = (
            int(config["max_turns"]) if config.get("max_turns") is not None else None
        )

    def complete(self, messages, **overrides):
        """Run one turn and attach the agent's tool calls to the response.

        As in the Claude Code backend, the handler hands them over in
        ``provider_specific_fields`` so LiteLLM does not reshape them, and
        they are set here, after normalisation.
        """
        response = super().complete(messages, **overrides)
        message = None
        choices = getattr(response.raw_response, "choices", None)
        if choices:
            message = getattr(choices[0], "message", None)
        fields = getattr(message, "provider_specific_fields", None) or {}
        response.tool_calls = list(fields.get("codex_tool_calls") or [])
        return response

    def _build_handler(self) -> Any:
        handler_cls = _get_codex_custom_llm_class()
        return handler_cls(
            binary=self.binary,
            model=self.name,
            system_prompt=self.system_prompt,
            append_system_prompt=self.append_system_prompt,
            max_turns=self.max_turns,
            cwd=self.cwd,
            timeout=self.timeout,
            extra_args=self.extra_args,
            log=self.logger,
        )

    def _call(self, litellm: Any, messages: List[Dict[str, Any]]) -> Any:
        try:
            return litellm.completion(
                model=self.litellm_model,
                messages=messages,
                api_key=self.actual_api_key,
            )
        except Exception:
            # Some LiteLLM versions route provider names containing "codex"
            # to OpenAI before checking ``custom_provider_map``. If that
            # happens, fall back to the registered custom handler directly.
            self.logger.warning(
                f"Codex litellm dispatch failed for backend {self.id}; "
                "retrying through direct custom handler.",
                exc_info=True,
            )
            return self._custom_handler.completion(
                model=self.litellm_model,
                messages=messages,
            )


__all__ = ["CodexModel"]
