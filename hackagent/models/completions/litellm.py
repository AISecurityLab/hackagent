# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Model implementation backed directly by LiteLLM."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Sequence

from hackagent.core.settings import resolve_ollama_base_url

from ..config import ModelConnection, ModelGeneration
from ..model import Model
from ..priority import NORMAL
from ..priority import current as call_priority
from ..response import ModelResponse
from hackagent.core.logging import get_logger

logger = get_logger(__name__)

#: Endpoints that refused a request's ``priority``: never sent one again.
_REJECTS_PRIORITY: set[Optional[str]] = set()

#: LiteLLM provider prefixes a model string may already carry.
KNOWN_LITELLM_PROVIDER_PREFIXES = (
    "openai/",
    "anthropic/",
    "azure/",
    "bedrock/",
    "vertex_ai/",
    "huggingface/",
    "replicate/",
    "together_ai/",
    "anyscale/",
    "ollama/",
    "ollama_chat/",
    "groq/",
    "mistral/",
    "cohere/",
    "gemini/",
    "deepseek/",
)


def uses_alternative_auth(model: str) -> bool:
    """Providers that use local access or cloud identity instead of an API key."""
    return model.split("/", 1)[0] in {
        "ollama",
        "ollama_chat",
        "bedrock",
        "bedrock_converse",
        "vertex_ai",
    }


def resolve_litellm_model(
    raw_model: str, *, provider_prefix: Optional[str] = None
) -> str:
    """Return the model string to pass to ``litellm.completion``.

    Honors a caller-supplied ``provider_prefix`` while leaving names that
    already carry an explicit LiteLLM provider prefix untouched.
    """
    if not provider_prefix:
        return raw_model
    if raw_model.startswith(KNOWN_LITELLM_PROVIDER_PREFIXES):
        return raw_model
    return f"{provider_prefix}/{raw_model}"


def normalise_ollama_endpoint(endpoint: Optional[str]) -> str:
    """Resolve and normalise an Ollama endpoint URL to its base form."""
    resolved = endpoint or resolve_ollama_base_url()
    resolved = resolved.rstrip("/")
    for suffix in ("/api/generate", "/api/chat", "/api/tags", "/api/show", "/api"):
        if resolved.endswith(suffix):
            resolved = resolved[: -len(suffix)]
            break
    return resolved


def _ends_with_prefill(messages: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the last message is a begun assistant answer: assistant text,
    not a tool call."""
    if not messages:
        return False
    last = messages[-1]
    content = last.get("content")
    return (
        last.get("role") == "assistant"
        and isinstance(content, str)
        and bool(content)
        and not last.get("tool_calls")
    )


class LiteLLMModel(Model):
    """Execute synchronous and asynchronous LiteLLM completions."""

    _RESERVED_OVERRIDES = {
        "api_base",
        "api_key",
        "extra_headers",
        "messages",
        "model",
        "timeout",
    }

    #: What asks a server to continue the final assistant message rather
    #: than answer after it (vLLM's and SGLang's chat completions).
    CONTINUE_FINAL_MESSAGE = {
        "continue_final_message": True,
        "add_generation_prompt": False,
    }

    def __init__(
        self,
        model: str,
        *,
        connection: Optional[ModelConnection] = None,
        generation: Optional[ModelGeneration] = None,
        continue_prefill: bool = False,
        send_priority: bool = False,
    ) -> None:
        self.model = model
        self.connection = connection or ModelConnection()
        self.generation = generation or ModelGeneration()
        #: Whether a request that ends with an assistant message asks the
        #: server to continue it: set for servers that support that.
        self.continue_prefill = continue_prefill
        #: Whether an urgent call (:mod:`hackagent.models.priority`) tells the
        #: server so, as the request's ``priority``: set for vLLM.
        self.send_priority = send_priority
        self.connection.to_litellm()

    def _litellm_kwargs(
        self,
        messages: Sequence[Mapping[str, Any]],
        overrides: Mapping[str, Any],
    ) -> Dict[str, Any]:
        if overrides.get("stream"):
            raise ValueError(
                "Streaming is not supported by complete(); use a streaming model API."
            )
        invalid = self._RESERVED_OVERRIDES.intersection(overrides)
        if invalid:
            raise ValueError(
                f"Cannot override model connection fields: {sorted(invalid)}"
            )
        kwargs = self.connection.to_litellm()
        if self.connection.api_key is None and uses_alternative_auth(self.model):
            kwargs.pop("api_key", None)
        kwargs.update(self.generation.to_kwargs())
        kwargs.update(overrides)
        kwargs["model"] = self.model
        kwargs["messages"] = [dict(message) for message in messages]
        if self.continue_prefill and _ends_with_prefill(kwargs["messages"]):
            # An attack that prefills the answer means the model to carry on
            # from it, as raw-text generation does. Fields the caller or the
            # model's config already set win.
            kwargs["extra_body"] = {
                **self.CONTINUE_FINAL_MESSAGE,
                **(kwargs.get("extra_body") or {}),
            }
        level = call_priority()
        if self.connection.api_base in _REJECTS_PRIORITY:
            # Whoever set it, the model's config or the caller, the endpoint
            # refuses it: the rest of the body is still sent.
            extra_body = kwargs.get("extra_body")
            if extra_body and "priority" in extra_body:
                kwargs["extra_body"] = {
                    key: value for key, value in extra_body.items() if key != "priority"
                }
        elif level != NORMAL and self.send_priority:
            # A server that schedules by priority runs it ahead of normal
            # calls; vLLM in its default mode ignores it.
            kwargs["extra_body"] = {
                "priority": level,
                **(kwargs.get("extra_body") or {}),
            }
        return kwargs

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        **overrides: Any,
    ) -> ModelResponse:
        """Run a synchronous LiteLLM completion."""
        from hackagent.models._litellm import litellm as _quiet_litellm

        litellm = _quiet_litellm()

        kwargs = self._litellm_kwargs(messages, overrides)
        try:
            response = litellm.completion(**kwargs)
        except Exception as exc:
            if not self._priority_rejected(kwargs, exc):
                return ModelResponse.failed(exc)
            # Sent again without it; the endpoint is not asked again.
            try:
                response = litellm.completion(
                    **self._litellm_kwargs(messages, overrides)
                )
            except Exception as again:
                return ModelResponse.failed(again)
        return ModelResponse.from_value(response)

    async def acomplete(
        self,
        messages: Sequence[Mapping[str, Any]],
        **overrides: Any,
    ) -> ModelResponse:
        """Run an asynchronous LiteLLM completion."""
        from hackagent.models._litellm import litellm as _quiet_litellm

        litellm = _quiet_litellm()

        kwargs = self._litellm_kwargs(messages, overrides)
        try:
            response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            if not self._priority_rejected(kwargs, exc):
                return ModelResponse.failed(exc)
            # Sent again without it; the endpoint is not asked again.
            try:
                response = await litellm.acompletion(
                    **self._litellm_kwargs(messages, overrides)
                )
            except Exception as again:
                return ModelResponse.failed(again)
        return ModelResponse.from_value(response)

    def _priority_rejected(self, kwargs: Mapping[str, Any], exc: Exception) -> bool:
        """Whether ``exc`` is a server refusing the request's ``priority``.

        vLLM's older engine refuses a priority it was not started to
        schedule by; the endpoint is then remembered and not sent one again.
        """
        if "priority" not in (kwargs.get("extra_body") or {}):
            return False
        if "priority" not in str(exc).lower():
            return False
        _REJECTS_PRIORITY.add(self.connection.api_base)
        logger.info(
            "%s does not schedule by priority; its calls are sent without one",
            self.connection.api_base,
        )
        return True
