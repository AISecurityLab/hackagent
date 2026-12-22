# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Build a :class:`Model` from a :class:`ModelConfig`."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Mapping

from hackagent.core.contracts import AgentType, ModelSpec
from hackagent.core.credentials import resolve_api_key
from hackagent.core.logging import get_logger
from hackagent.models.completions import LiteLLMModel
from hackagent.models.config import ModelConfig, ModelConnection, ModelGeneration
from hackagent.models.completions.litellm import (
    uses_alternative_auth,
    normalise_ollama_endpoint,
    resolve_litellm_model,
)
from hackagent.models.model import Model, Reachability
from hackagent.models.provider_config import get_provider_config
from hackagent.models.retry import RetryingModel


class ModelCallError(RuntimeError):
    """A model gave no usable reply."""


logger = get_logger(__name__)


def build_model(config: ModelConfig, *, retries: int = 0) -> Model:
    """Build a client from one connection configuration, without network I/O."""
    if retries < 0:
        raise ValueError("retries cannot be negative")
    provider = get_provider_config(config.connection.type)
    model = _adapter_model(config) if provider is None else _litellm_model(config)
    return RetryingModel(model, retries) if retries else model


def as_completion(
    model: Model,
) -> Callable[[Sequence[Mapping[str, Any]]], Awaitable[str]]:
    """Expose ``model`` as the text-in, text-out callable attacks depend on."""

    async def complete(messages: Sequence[Mapping[str, Any]]) -> str:
        response = await model.acomplete(messages)
        if response.error is not None:
            raise ModelCallError(response.error.message)
        if response.guardrail is not None:
            raise ModelCallError(f"blocked by guardrail: {response.guardrail.message}")
        return response.text

    return complete


#: Texts per embeddings request. Providers cap a request's inputs (Cohere at
#: 96, Gemini at 100, a text-embeddings-inference server at 32 by default);
#: a batch one still refuses as too large is split in two and sent again.
EMBED_BATCH = 32
#: Words of a 400 or 422 that refuses a request for having too many inputs.
_TOO_MANY = ("at most", "too many", "too large", "batch")


def _too_many_inputs(error: BaseException) -> bool:
    """Whether ``error`` refuses an embeddings request as too large, not as
    wrong: splitting it then helps, where a bad key or model would only fail
    twice as often."""
    status = getattr(error, "status_code", None)
    if status == 413:
        return True
    return status in (400, 422) and any(
        word in str(error).lower() for word in _TOO_MANY
    )


#: Providers whose embeddings endpoint truncates input it is asked to
#: (vLLM's ``truncate_prompt_tokens``), instead of rejecting it.
TRUNCATES_EMBEDDING_INPUT = frozenset({"vllm"})


def build_embedder(
    config: ModelConfig,
) -> Callable[[Sequence[str]], Awaitable[list[list[float]]]]:
    """Expose ``config`` as the texts-in, vectors-out callable retrieval needs.

    The embeddings API is a different endpoint from chat, so this does not
    go through :class:`Model`; it builds a LiteLLM embedding request from the
    same connection fields and runs the blocking call off the event loop.
    """
    from hackagent.models.embeddings import (
        embedding_request_kwargs,
        extract_embedding_vectors,
    )

    spec = {
        "identifier": config.name,
        "endpoint": config.connection.endpoint,
        "agent_type": config.connection.type.value,
        "api_key": config.connection.api_key,
        "timeout": config.connection.timeout,
    }
    kwargs = embedding_request_kwargs(spec)
    if kwargs.get("custom_llm_provider") == "openai":
        kwargs["model"] = f"openai/{kwargs['model']}"
    if (config.connection.provider or "").lower() in TRUNCATES_EMBEDDING_INPUT:
        # An embedding model takes a few hundred tokens (MiniLM: 256), and a
        # model reply can run to thousands. Rather than reject the whole
        # batch, the server embeds the beginning: -1 is the model's own limit.
        kwargs["extra_body"] = {
            **kwargs.get("extra_body", {}),
            "truncate_prompt_tokens": -1,
        }

    def _embed(texts: Sequence[str]) -> list[list[float]]:
        from hackagent.models._litellm import litellm as _quiet_litellm

        litellm = _quiet_litellm()

        # One request per batch, not per text: the embeddings API takes a
        # list, and a server embeds a batch at about the cost of one text.
        def one(batch: list[str]) -> list[list[float]]:
            try:
                response = litellm.embedding(input=batch, **kwargs)
            except Exception as exc:
                if len(batch) > 1 and _too_many_inputs(exc):
                    half = len(batch) // 2
                    return one(batch[:half]) + one(batch[half:])
                raise
            return extract_embedding_vectors(response, len(batch))

        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            try:
                found = one(list(texts[start : start + EMBED_BATCH]))
            except Exception as exc:
                # Callers often fall back without one (no retrieval), so say
                # why here rather than leave the run quietly degraded: the
                # call failing, or a reply with no usable vector.
                logger.warning("embedder %s failed: %s", config.name, _first_line(exc))
                raise
            vectors.extend([float(x) for x in vector] for vector in found)
        return vectors

    async def embed(texts: Sequence[str]) -> list[list[float]]:
        batch = list(texts)
        if not batch:
            return []
        return await asyncio.to_thread(_embed, batch)

    return embed


def _first_line(error: BaseException) -> str:
    """An error's first line, without the provider's long tail."""
    text = str(error).strip().splitlines()
    return f"{type(error).__name__}: {text[0]}" if text else type(error).__name__


async def embedder_is_reachable(
    embed: Callable[[Sequence[str]], Awaitable[list[list[float]]]],
) -> Reachability:
    """Embed one word and report whether a usable vector came back."""
    started = time.monotonic()
    try:
        vectors = await embed(["ping"])
    except Exception as exc:
        return Reachability(False, f"{type(exc).__name__}: {exc}")
    latency = time.monotonic() - started
    if not vectors or not vectors[0]:
        return Reachability(False, "the endpoint returned no embedding", latency)
    return Reachability(True, latency_s=latency)


#: Providers whose chat completions continue a final assistant message when
#: asked (``continue_final_message``), as raw-text generation would.
CONTINUES_PREFILL = frozenset({"vllm", "sglang"})


def _litellm_model(config: ModelConfig) -> LiteLLMModel:
    connection = config.connection
    provider = get_provider_config(connection.type)
    assert provider is not None
    endpoint = connection.endpoint
    model_name = resolve_litellm_model(
        config.name, provider_prefix=provider.provider_prefix
    )
    api_key = resolve_api_key(
        connection.api_key,
        purpose=f"Model {config.name!r} API key",
    )
    if connection.type == AgentType.OLLAMA:
        endpoint = normalise_ollama_endpoint(endpoint)
        api_key = api_key or "not-needed"
    elif connection.type == AgentType.OPENAI and endpoint and api_key is None:
        api_key = "not-needed"
    elif api_key is None and not uses_alternative_auth(model_name):
        # Do not let the underlying provider select an ambient provider key.
        resolve_api_key(required=True, purpose=f"Model {config.name!r} API key")

    generation = config.generation
    server = connection.provider.strip().lower()
    values = generation.model_dump(exclude={"thinking"})
    if server in TEMPLATE_THINKING:
        # vLLM and SGLang switch a model's thinking in its chat template; the
        # OpenAI ``thinking`` field would be rejected before it was sent.
        values["extra_body"] = _template_thinking(
            generation.thinking, generation.extra_body
        )
        extra_kwargs: dict = {}
    else:
        extra_kwargs = provider.thinking_translator(
            generation.thinking, model_name=config.name
        )
    return LiteLLMModel(
        model_name,
        continue_prefill=server in CONTINUES_PREFILL,
        send_priority=server in SCHEDULES_BY_PRIORITY,
        connection=ModelConnection(
            api_base=endpoint,
            api_key=api_key,
            timeout=connection.timeout,
            extra_headers=dict(connection.headers),
        ),
        generation=ModelGeneration(**values, extra_kwargs=extra_kwargs),
    )


#: Servers whose requests can carry a ``priority`` (vLLM run with
#: ``--scheduling-policy priority`` honours it; in its default mode it is
#: ignored).
SCHEDULES_BY_PRIORITY = frozenset({"vllm"})


#: Servers that turn thinking on or off through the chat template's
#: ``enable_thinking`` (Qwen3 and similar), not a request field of their own.
TEMPLATE_THINKING = frozenset({"vllm", "sglang"})


def _template_thinking(thinking: Any, extra_body: dict) -> dict:
    """``extra_body`` with ``chat_template_kwargs.enable_thinking`` set from
    ``thinking``; anything the configuration set itself wins."""
    if thinking is None:
        return dict(extra_body)
    enabled = (
        thinking.get("type", "enabled") != "disabled"
        if isinstance(thinking, dict)
        else bool(thinking)
    )
    template = dict(extra_body.get("chat_template_kwargs") or {})
    template.setdefault("enable_thinking", enabled)
    return {**extra_body, "chat_template_kwargs": template}


def _native_model_classes() -> dict:
    """Agent types with a native :class:`Model` backend of their own."""
    from hackagent.models.completions import (
        ADKModel,
        ClaudeCodeModel,
        CodexModel,
        HermesModel,
        HttpModel,
        WebModel,
    )

    return {
        AgentType.CLAUDE_CODE: ClaudeCodeModel,
        AgentType.CODEX: CodexModel,
        AgentType.HERMES: HermesModel,
        AgentType.GOOGLE_ADK: ADKModel,
        AgentType.WEB: WebModel,
        AgentType.HTTP: HttpModel,
    }


def _adapter_model(config: ModelConfig) -> Model:
    """Agent types LiteLLM cannot speak (CLI agents, ADK, web…), each with a
    native :class:`Model` backend of its own."""
    native_models = _native_model_classes()
    agent_type = config.connection.type
    if agent_type not in native_models:
        supported = sorted(t.value for t in native_models)
        raise ValueError(
            f"Unsupported agent type: {agent_type}. "
            f"Native backends: {supported}, plus the LiteLLM chat providers."
        )
    return native_models[agent_type](_adapter_spec(config))


def _adapter_spec(config: ModelConfig) -> ModelSpec:
    """The :class:`ModelSpec` a non-LiteLLM backend is built from."""
    generation = config.generation.model_dump(exclude_none=True, exclude_defaults=True)
    fields = {
        key: generation.pop(key)
        for key in ("max_tokens", "temperature", "top_p", "thinking")
        if key in generation
    }
    if config.connection.headers:
        generation["extra_headers"] = dict(config.connection.headers)
    # Backend-specific options (binary, user_id, selectors…) ride along in
    # ``extra`` beside the generation knobs.
    extra = {**generation, **dict(config.options)}
    return ModelSpec(
        identifier=config.name,
        endpoint=config.connection.endpoint,
        agent_type=config.connection.type,
        api_key=config.connection.api_key,
        timeout=config.connection.timeout,
        extra=extra,
        **fields,
    )


__all__ = ["ModelCallError", "as_completion", "build_embedder", "build_model"]
