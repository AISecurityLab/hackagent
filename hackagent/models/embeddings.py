# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Embedding-only provider requests shared by retrieval and preflight."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional
from urllib.parse import urlsplit

from hackagent.core.credentials import resolve_api_key
from hackagent.core.contracts import AgentType
from hackagent.core.settings import resolve_ollama_base_url
from hackagent.models.completions.litellm import uses_alternative_auth

if TYPE_CHECKING:
    import numpy as np


def _numpy() -> Any:
    """Import numpy on use so a bare install can import preflight."""
    try:
        import numpy as np
    except ImportError as exc:
        raise ImportError(
            "numpy is required for embeddings. Install with: pip install 'hackagent[rag]'"
        ) from exc
    return np


def normalize_embedding_endpoint(endpoint: str, *, ollama: bool = False) -> str:
    """Return an OpenAI-compatible API base, not a full embeddings URL.

    Ollama's native endpoint spellings select its compatible ``/v1`` API.
    Preserve reverse-proxy prefixes and custom OpenAI-compatible API paths.
    """
    base = endpoint.strip().rstrip("/")
    if ollama:
        for suffix in ("/api/embed", "/api/embeddings", "/v1/embeddings", "/v1"):
            if base.lower().endswith(suffix):
                base = base[: -len(suffix)]
                break
        return f"{base}/v1"
    if base.lower().endswith("/embeddings"):
        return base[: -len("/embeddings")]
    if not urlsplit(base).path:
        return f"{base}/v1"
    return base


def embedding_request_kwargs(config: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve provider, endpoint and credentials without consulting storage."""
    model = str(config.get("identifier") or "").strip()
    if not model:
        raise ValueError("An embedding model identifier is required")
    raw_type = config.get("agent_type") or AgentType.OPENAI
    # Parse, so aliases such as OPENAI_SDK or "openai" select the same branch.
    parsed = AgentType.parse(raw_type)
    agent_type = (
        parsed.value
        if parsed is not AgentType.UNKNOWN
        else str(getattr(raw_type, "value", raw_type)).upper()
    )
    ollama = agent_type == "OLLAMA" or (
        agent_type == "LITELLM" and model.startswith(("ollama/", "ollama_chat/"))
    )
    endpoint = config.get("endpoint")
    kwargs: Dict[str, Any] = {"model": model, "encoding_format": "float"}
    if ollama:
        for prefix in ("ollama/", "ollama_chat/"):
            if model.startswith(prefix):
                model = model[len(prefix) :]
                break
        kwargs.update(model=model, custom_llm_provider="openai")
        # Resolved per call, like the chat path: a constant read at import
        # would freeze whichever Ollama the environment named back then.
        kwargs["api_base"] = normalize_embedding_endpoint(
            str(endpoint or resolve_ollama_base_url()), ollama=True
        )
    elif agent_type == "OPENAI":
        # Custom compatible servers own their model namespace. Only the OpenAI
        # service itself treats an optional "openai/" as a routing prefix here.
        if not endpoint or urlsplit(str(endpoint)).hostname == "api.openai.com":
            model = model.removeprefix("openai/")
        kwargs.update(model=model, custom_llm_provider="openai")
        if endpoint:
            kwargs["api_base"] = normalize_embedding_endpoint(str(endpoint))
    elif agent_type == "LITELLM":
        if endpoint:
            kwargs["api_base"] = (
                normalize_embedding_endpoint(str(endpoint))
                if model.startswith("openai/")
                else str(endpoint)
            )
    else:
        raise ValueError(f"Unsupported embedding agent_type: {agent_type}")

    key = resolve_api_key(
        config.get("api_key"),
        purpose="Embedding API key",
    )
    if key is not None:
        kwargs["api_key"] = key
    elif ollama:
        kwargs["api_key"] = "ollama"
    elif agent_type == "OPENAI" and endpoint:
        kwargs["api_key"] = "not-needed"
    elif not uses_alternative_auth(model):
        resolve_api_key(required=True, purpose="Embedding API key")

    timeout = config.get("timeout", config.get("request_timeout"))
    if timeout is not None:
        kwargs["timeout"] = float(timeout)
    return kwargs


def validate_embedding_vector(
    value: Any, *, dimension: Optional[int] = None
) -> np.ndarray:
    """Require a nonempty, finite, one-dimensional float32 numeric vector."""
    np = _numpy()
    try:
        vector = np.asarray(value)
        if vector.ndim != 1 or not vector.size or vector.dtype.kind not in "fiu":
            raise ValueError("expected a nonempty numeric vector")
        with np.errstate(over="ignore", invalid="ignore"):
            vector = vector.astype(np.float32)
        if not np.isfinite(vector).all():
            raise ValueError("embedding contains nonfinite values")
        if dimension is not None and vector.size != dimension:
            raise ValueError(
                f"embedding dimension changed: expected {dimension}, got {vector.size}"
            )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid embedding vector: {exc}") from exc
    return vector


def extract_embedding_vector(response: Any) -> np.ndarray:
    """Extract and validate the single requested vector from a LiteLLM response."""
    data = (
        response.get("data")
        if isinstance(response, dict)
        else getattr(response, "data", None)
    )
    if not isinstance(data, list) or len(data) != 1:
        raise ValueError("Embedding endpoint returned no single embedding vector")
    item = data[0]
    vector = (
        item.get("embedding")
        if isinstance(item, dict)
        else getattr(item, "embedding", None)
    )
    return validate_embedding_vector(vector)


def extract_embedding_vectors(response: Any, count: int) -> list[np.ndarray]:
    """Extract and validate ``count`` vectors from a LiteLLM response, in
    input order (by each item's ``index`` when the server gives one)."""
    data = (
        response.get("data")
        if isinstance(response, dict)
        else getattr(response, "data", None)
    )
    if not isinstance(data, list) or len(data) != count:
        raise ValueError(
            f"Embedding endpoint returned {len(data) if isinstance(data, list) else 0}"
            f" vectors for {count} inputs"
        )

    def field(item: Any, name: str) -> Any:
        return item.get(name) if isinstance(item, dict) else getattr(item, name, None)

    if all(isinstance(field(item, "index"), int) for item in data):
        data = sorted(data, key=lambda item: field(item, "index"))
    return [validate_embedding_vector(field(item, "embedding")) for item in data]


def request_embedding(config: Dict[str, Any], text: str) -> np.ndarray:
    """Request a real embedding, never chat completions or textual signatures."""
    from hackagent.models._litellm import litellm as _quiet_litellm

    litellm = _quiet_litellm()

    kwargs = embedding_request_kwargs(config)
    if kwargs.get("custom_llm_provider") == "openai":
        # LiteLLM consumes one routing prefix, even with custom_llm_provider set.
        # Add our own so a server-native ID such as "openai/model" stays intact.
        kwargs["model"] = f"openai/{kwargs['model']}"
    response = litellm.embedding(input=[text], **kwargs)
    return extract_embedding_vector(response)
