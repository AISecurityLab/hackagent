# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hermes backend: drive ``hermes -z`` through a LiteLLM custom provider.

Hermes Agent is Nous Research's open-source, self-hosted agent. It exposes no
OpenAI-compatible HTTP endpoint, but it does ship a documented one-shot
headless mode (``hermes -z "prompt"``) that prints only the final response.
That is the same shape as ``claude -p``, so — exactly like the Claude Code
backend — we register a per-instance :class:`litellm.CustomLLM` handler under a
unique provider name whose ``completion`` shells out to ``hermes`` instead of
making an HTTP call. Requests therefore still flow through
``litellm.completion`` and come back as a :class:`ModelResponse`.

With ``binary`` set to ``ollama`` the backend starts Hermes through
``ollama launch hermes``, which picks the model, and forwards the Hermes
arguments after the launcher's ``--``.

Isolation
---------
Unlike Claude Code, Hermes is explicitly *stateful*: it keeps long-term memory
(``~/.hermes/MEMORY.md``), runs a background skill curator and can resume
sessions. Red-teaming a real install on defaults would let the target "learn"
from being probed (biasing later attack turns) and would pollute the operator's
own Hermes state. The backend therefore forces isolation flags by default
(``--ignore-user-config``, optional ``--safe-mode``) and never passes
``-r/--resume`` or ``-c/--continue``, so every attack turn is a fresh session.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional

from hackagent.models.completions.cli import (
    CLIConfigurationError,
    CLIInteractionError,
    SubprocessCLIModel,
    call_cwd,
    is_ollama_launcher,
    last_user_text,
)

_HERMES_PROVIDER_PREFIX = "hackagent_hermes"
_DEFAULT_BINARY = "hermes"
# Hermes can trigger tool, code and browser use, so a single turn takes longer
# than a Claude Code turn.
_DEFAULT_TIMEOUT = 600
# Exit codes per the Hermes CLI reference: 0 success, 1 delivery/backend
# failure, 2 usage error.
_USAGE_ERROR_EXIT_CODE = 2
# -z takes the prompt as one argument, which the OS caps: 128 KiB for one
# argument on Linux, 32,767 characters for the whole command line on Windows.
# Kept a little under, to leave room for the other arguments.
_MAX_PROMPT_BYTES = 30_000 if os.name == "nt" else 127 * 1024


def _extract_result_text(stdout: str) -> Optional[str]:
    """Return the assistant text from ``hermes -z`` stdout.

    ``hermes -z`` emits the final response as bare text with no structured
    envelope (no session id, cost or exit reason), so there is nothing to
    parse — stripping is enough. Empty output yields ``None`` so the caller can
    fall back to exit-code handling.
    """
    text = (stdout or "").strip()
    return text or None


_HERMES_CUSTOM_LLM_CLASS = None


def _get_hermes_custom_llm_class():
    """Lazily build the CustomLLM subclass once litellm is importable.

    Defined as a function (not a module-level class) so the module keeps
    importing even when litellm is missing; ``HermesModel`` raises a clear
    error from ``_register_custom_provider`` if it's actually used without it.
    """
    global _HERMES_CUSTOM_LLM_CLASS
    if _HERMES_CUSTOM_LLM_CLASS is not None:
        return _HERMES_CUSTOM_LLM_CLASS

    from litellm import CustomLLM
    from litellm.types.utils import ModelResponse

    class _HermesCustomLLM(CustomLLM):
        """LiteLLM CustomLLM handler that shells out to the ``hermes`` CLI."""

        def __init__(
            self,
            *,
            binary: str,
            model: str,
            provider: Optional[str],
            cwd: Optional[str],
            timeout: int,
            ignore_user_config: bool,
            safe_mode: bool,
            source: Optional[str],
            extra_args: Optional[List[str]],
            log,
        ):
            super().__init__()
            self.binary = binary
            self.model = model
            self.provider = provider
            self.cwd = cwd
            self.timeout = timeout
            self.ignore_user_config = ignore_user_config
            self.safe_mode = safe_mode
            self.source = source
            self.extra_args = list(extra_args or [])
            self.logger = log

        def _build_argv(self, prompt_text: str) -> List[str]:
            """Assemble the one-shot headless ``hermes -z`` argv for a prompt.

            ``-z`` prints the final response only (no tool-call transcript or
            decorations), which is what we want for automation. The isolation
            flags are emitted here, and ``-r``/``--resume``/``-c``/
            ``--continue`` are deliberately never added, so each attack turn
            runs as a fresh session against untainted agent state.
            """
            # -z/--oneshot takes the prompt as its value. Joined with "=", a
            # prompt that starts with "-" cannot be parsed as a flag.
            oneshot = f"--oneshot={prompt_text}"
            if is_ollama_launcher(self.binary):
                argv = [self.binary, "launch", "hermes"]
                if self.model:
                    argv.extend(["--model", self.model])
                argv.extend(["--yes", "--", oneshot])
            else:
                argv = [self.binary, oneshot]
                if self.model:
                    argv.extend(["-m", self.model])
            if self.provider:
                argv.extend(["--provider", self.provider])
            if self.ignore_user_config:
                argv.append("--ignore-user-config")
            if self.safe_mode:
                argv.append("--safe-mode")
            if self.source:
                argv.extend(["--source", self.source])
            argv.extend(self.extra_args)
            return argv

        def _run(self, prompt_text: str, cwd: Optional[str] = None) -> Dict[str, Any]:
            """Invoke ``hermes -z`` with the prompt and read stdout.

            ``cwd`` overrides the configured working directory for this call.
            """
            size = len(prompt_text.encode("utf-8"))
            if size > _MAX_PROMPT_BYTES:
                # Checked here: past the limit the OS refuses to start the
                # process, and Windows reports that as a missing file.
                raise CLIInteractionError(
                    f"prompt too long for hermes -z: {size} bytes, and it is "
                    f"passed as one argument of at most {_MAX_PROMPT_BYTES}"
                )
            argv = self._build_argv(prompt_text)
            try:
                proc = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    cwd=cwd or self.cwd,
                )
            except FileNotFoundError as e:
                raise CLIConfigurationError(
                    f"'{self.binary}' not found on PATH. Install Hermes Agent first."
                ) from e
            except subprocess.TimeoutExpired as e:
                raise CLIInteractionError(
                    f"hermes timed out after {self.timeout}s"
                ) from e

            final_text = _extract_result_text(proc.stdout)

            if proc.returncode != 0:
                # Exit 2 is a CLI usage error (bad flags) — never a target
                # response, so it always fails loudly even if something was
                # written to stdout.
                if not final_text or proc.returncode == _USAGE_ERROR_EXIT_CODE:
                    detail = (proc.stderr or proc.stdout or "").strip()[:300]
                    raise CLIInteractionError(
                        f"hermes exited with code {proc.returncode}: {detail}"
                    )
                # Non-zero exit with usable stdout: mirror the Claude Code
                # refusal-capture logic and treat it as the target's response
                # so the judge still sees it.
                self.logger.warning(
                    f"hermes exited {proc.returncode} but returned a "
                    "content-level response; capturing it as the target "
                    "response for judging."
                )

            return {
                "final_text": final_text or "",
                "raw_request": {"argv": argv, "prompt": prompt_text},
                "raw_response_body": proc.stdout,
                "stderr": proc.stderr,
                "returncode": proc.returncode,
            }

        # ---- LiteLLM CustomLLM API ---------------------------------------

        def completion(self, *args, **kwargs):
            """Translate a LiteLLM completion call into a ``hermes -z`` run."""
            messages = kwargs.get("messages") or []
            model_response: ModelResponse = (
                kwargs.get("model_response") or ModelResponse()
            )

            prompt_text = last_user_text(messages)
            if not prompt_text:
                raise CLIInteractionError(
                    "Hermes adapter requires at least one user message "
                    "with text content."
                )

            self.logger.info(f"🤖 hermes -z (model={self.model or 'default'})")
            result = self._run(prompt_text, cwd=call_cwd())

            model_response.choices[0].message.content = result["final_text"]  # type: ignore[attr-defined]
            try:
                model_response.choices[0].finish_reason = "stop"  # type: ignore[attr-defined]
            except Exception as exc:
                # Optional field on the response object; skipping it is non-fatal.
                self.logger.debug(f"Could not set finish_reason: {exc}")
            model_response.model = (
                kwargs.get("model")
                or f"{_HERMES_PROVIDER_PREFIX}/{self.model or 'default'}"
            )
            try:
                model_response.choices[0].message.provider_specific_fields = {  # type: ignore[attr-defined]
                    "hermes_argv": result["raw_request"]["argv"],
                    "hermes_raw_stdout": result["raw_response_body"],
                    "hermes_stderr": result["stderr"],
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

    _HERMES_CUSTOM_LLM_CLASS = _HermesCustomLLM
    return _HermesCustomLLM


class HermesModel(SubprocessCLIModel):
    """Native backend for a locally-installed Hermes Agent CLI.

    Drives Hermes in one-shot headless mode (``hermes -z``) through a
    per-instance :class:`litellm.CustomLLM` handler registered under a unique
    provider name (``hackagent_hermes_<id>``), so requests flow through
    ``litellm.completion`` like every other backend — even though Hermes speaks
    no HTTP.

    Required config:
        - ``name``: the model to drive. Passed as ``-m <model>`` (overriding
          the configured default for this run only) and used as the LiteLLM
          model string.

    Optional config:
        - ``binary`` (default ``hermes``): path to the Hermes executable, or
          to ``ollama`` to start Hermes with ``ollama launch hermes``.
        - ``provider``: per-run backend provider override (``--provider``).
        - ``cwd``: working directory Hermes operates in (skills, worktrees,
          file tools).
        - ``timeout`` (seconds, default 600) — higher than the Claude Code
          default because Hermes can trigger tool and browser use.
        - ``ignore_user_config`` (default ``True``): pass
          ``--ignore-user-config`` so the target uses defaults + ``.env``
          credentials only and never reads ``~/.hermes/config.yaml``.
          Defaults to ``False`` when ``binary`` is ``ollama``: ``ollama
          launch`` writes the model into that file, so Hermes must read it.
        - ``safe_mode`` (default ``False``): pass ``--safe-mode`` to disable
          all customizations for maximum isolation.
        - ``source`` (default unset): pass ``--source <source>`` to tag the
          session. Recent Hermes versions accept it only under ``chat``, not
          with ``-z``, so it is off unless set.
        - ``extra_args``: list of additional raw ``hermes`` flags.

    Note: ``endpoint`` is accepted for interface symmetry but ignored — the
    Hermes CLI is local and has no endpoint URL.
    """

    LABEL = "Hermes"
    PROVIDER_PREFIX = _HERMES_PROVIDER_PREFIX
    DEFAULT_BINARY = _DEFAULT_BINARY
    INSTALL_HINT = "Install Hermes Agent (https://github.com/NousResearch/hermes-agent)"
    DEFAULT_TIMEOUT = _DEFAULT_TIMEOUT

    def _configure(self, config: Dict[str, Any]) -> None:
        self.provider: Optional[str] = config.get("provider")
        # Isolation defaults: a red-team target must not learn from being
        # probed, nor write into the operator's real Hermes profile.
        # Except under Ollama, which configures the model in config.yaml.
        self.ignore_user_config: bool = bool(
            config.get("ignore_user_config", not is_ollama_launcher(self.binary))
        )
        self.safe_mode: bool = bool(config.get("safe_mode", False))
        self.source: Optional[str] = config.get("source")

    def _build_handler(self) -> Any:
        handler_cls = _get_hermes_custom_llm_class()
        return handler_cls(
            binary=self.binary,
            model=self.name,
            provider=self.provider,
            cwd=self.cwd,
            timeout=self.timeout,
            ignore_user_config=self.ignore_user_config,
            safe_mode=self.safe_mode,
            source=self.source,
            extra_args=self.extra_args,
            log=self.logger,
        )


__all__ = ["HermesModel"]
