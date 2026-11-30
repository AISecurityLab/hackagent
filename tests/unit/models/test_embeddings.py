# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Offline embedding provider and response validation regression tests."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
import pytest

try:  # openai >= 3 ships its own httpx fork and no longer uses httpx directly.
    import httpx2
except ImportError:  # pragma: no cover - depends on the installed openai major
    httpx2 = None

from hackagent.models.embeddings import (
    embedding_request_kwargs,
    extract_embedding_vector,
    normalize_embedding_endpoint,
    request_embedding,
)


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "/",
        "/v1",
        "/v1/",
        "/v1/embeddings",
        "/v1/embeddings/",
        "/api/embed",
        "/api/embeddings",
    ],
)
@pytest.mark.parametrize(
    "model",
    [
        "embeddinggemma:300m",
        "ollama/embeddinggemma:300m",
        "ollama_chat/embeddinggemma:300m",
    ],
)
def test_ollama_endpoint_and_prefix_normalization(suffix, model):
    kwargs = embedding_request_kwargs(
        {
            "identifier": model,
            "endpoint": "http://ollama.test/proxy" + suffix,
            "agent_type": "OLLAMA",
        }
    )
    assert kwargs == {
        "model": "embeddinggemma:300m",
        "custom_llm_provider": "openai",
        "encoding_format": "float",
        "api_base": "http://ollama.test/proxy/v1",
        "api_key": "ollama",
    }


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("https://example.test", "https://example.test/v1"),
        ("https://example.test/v1/", "https://example.test/v1"),
        ("https://example.test/v1/embeddings/", "https://example.test/v1"),
        ("https://example.test/api/v1/embeddings", "https://example.test/api/v1"),
        ("https://example.test/custom", "https://example.test/custom"),
        ("https://example.test/embeddings", "https://example.test"),
    ],
)
def test_compatible_endpoint_normalization(endpoint, expected):
    assert normalize_embedding_endpoint(endpoint) == expected


@pytest.mark.parametrize("agent_type", ["OPENAI", "OPENAI_SDK", "openai", "openai-sdk"])
def test_every_openai_spelling_selects_the_openai_transport(agent_type):
    kwargs = embedding_request_kwargs(
        {
            "identifier": "text-embedding-3-small",
            "agent_type": agent_type,
            "endpoint": "http://localhost:8000/v1",
        }
    )
    assert kwargs["custom_llm_provider"] == "openai"
    assert kwargs["api_base"] == "http://localhost:8000/v1"


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("explicit-key", "explicit-key"),
        ("EMBEDDING_KEY", "EMBEDDING_KEY"),
        ("${EMBEDDING_KEY}", "environment-key"),
    ],
)
def test_openai_keys(configured, expected):
    with patch.dict(
        "os.environ",
        {"EMBEDDING_KEY": "environment-key", "OPENAI_API_KEY": "openai-key"},
        clear=True,
    ):
        kwargs = embedding_request_kwargs(
            {
                "identifier": "openai/text-embedding-3-small",
                "agent_type": "OPENAI_SDK",
                "api_key": configured,
            }
        )
    assert kwargs["api_key"] == expected
    assert kwargs["model"] == "text-embedding-3-small"
    assert "api_base" not in kwargs


def test_no_storage_key_fallback_and_unset_env_reference():
    with patch.dict("os.environ", {"HACKAGENT_API_KEY": "storage-token"}, clear=True):
        with pytest.raises(ValueError, match="required"):
            embedding_request_kwargs({"identifier": "text-embedding-3-small"})
        with pytest.raises(ValueError, match="missing or empty"):
            embedding_request_kwargs(
                {"identifier": "model", "api_key": "${MISSING_KEY}"}
            )


def test_ollama_explicit_auth_and_slash_model_preserved():
    kwargs = embedding_request_kwargs(
        {
            "identifier": "org/embedding-model",
            "agent_type": "OLLAMA",
            "api_key": "ollama-auth",
        }
    )
    assert kwargs["model"] == "org/embedding-model"
    assert kwargs["api_key"] == "ollama-auth"


def test_litellm_provider_prefix_preserved():
    kwargs = embedding_request_kwargs(
        {
            "identifier": "cohere/embed-english-v3.0",
            "api_key": "cohere-test-key",
            "agent_type": "LITELLM",
        }
    )
    assert kwargs["model"] == "cohere/embed-english-v3.0"
    assert "custom_llm_provider" not in kwargs


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        "signature",
        ["1"],
        [True],
        [[1, 2]],
        [float("nan")],
        [float("inf")],
        [-float("inf")],
        [1e40],
        [1 + 2j],
        [None],
    ],
)
def test_invalid_embedding_vectors(value):
    with pytest.raises(ValueError):
        extract_embedding_vector({"data": [{"embedding": value}]})


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        {"data": []},
        {"data": "bad"},
        {"data": [{}, {}]},
        {"embeddings": [[1, 2]]},
    ],
)
def test_malformed_embedding_payload(response):
    with pytest.raises(ValueError):
        extract_embedding_vector(response)


def test_object_response_validation():
    vector = extract_embedding_vector(
        SimpleNamespace(data=[SimpleNamespace(embedding=[0.25, 1])])
    )
    np.testing.assert_array_equal(vector, [0.25, 1])
    assert vector.dtype == np.float32


@pytest.mark.parametrize("suffix", ["", "/v1", "/v1/embeddings", "/api/embed"])
def test_real_litellm_dispatch_uses_compatible_embedding_http_request(
    suffix, embedding_http_transport
):
    """Mock HTTP transport, not LiteLLM: exercise SDK URL construction offline."""
    vector = request_embedding(
        {
            "identifier": "ollama/embeddinggemma:300m",
            "agent_type": "OLLAMA",
            "endpoint": "http://embedding.test" + suffix,
        },
        "text to embed",
    )
    np.testing.assert_array_equal(vector, [0.25, 0.75])
    assert len(embedding_http_transport) == 1
    request = embedding_http_transport[0]
    assert str(request.url) == "http://embedding.test/v1/embeddings"
    payload = json.loads(request.content)
    assert payload["input"] == ["text to embed"]
    assert payload["model"] == "embeddinggemma:300m"
    assert "messages" not in payload


_LITELLM_COST_MAP_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)


@pytest.fixture(scope="module")
def local_litellm_cost_map():
    from litellm.litellm_core_utils.get_model_cost_map import GetModelCostMap

    return GetModelCostMap.load_local_model_cost_map()


@pytest.fixture
def embedding_http_transport(monkeypatch, local_litellm_cost_map):
    """Intercept real SDK requests; no provider or embedding function is mocked."""
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    requests = []
    unexpected_requests = []

    def send(_client, request, **kwargs):
        # A refresh started by another test can already be in flight before the
        # environment flag takes effect. Serve bundled prices, never the network.
        if request.method == "GET" and str(request.url) == _LITELLM_COST_MAP_URL:
            return httpx.Response(200, request=request, json=local_litellm_cost_map)
        if request.method != "POST" or not request.url.path.endswith("/embeddings"):
            unexpected_requests.append((request.method, str(request.url)))
            raise AssertionError(
                f"Unexpected network request: {unexpected_requests[-1]}"
            )
        requests.append(request)
        return httpx.Response(
            200,
            request=request,
            json={
                "object": "list",
                "model": json.loads(request.content)["model"],
                "data": [
                    {"object": "embedding", "index": 0, "embedding": [0.25, 0.75]}
                ],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    # Patch every HTTP client the SDKs may reach for. openai 3.x moved to the
    # `httpx2` fork, so patching only `httpx` lets its requests reach the
    # network — which is a real call to the provider, not a test failure the
    # assertions below would catch.
    clients = [httpx.Client] + ([httpx2.Client] if httpx2 is not None else [])
    with ExitStack() as stack:
        for client in clients:
            stack.enter_context(patch.object(client, "send", send))
        yield requests
    assert not unexpected_requests


def _fetch_remote_model_cost_map(url: str) -> dict:
    """litellm 1.101+ replacement for GetModelCostMap.fetch_remote_model_cost_map.

    The class method was removed; remote loads now go through the module-level
    retrying fetcher and return a ModelCostMapReloaded / Unavailable result.
    This helper keeps the old dict-shaped contract for the isolation test and
    still bypasses LITELLM_LOCAL_MODEL_COST_MAP (as an already-started refresh
    would).
    """
    import inspect
    import random
    import time

    from litellm.litellm_core_utils.get_model_cost_map import ModelCostMapReloaded

    fetch = _python_cost_map_fetcher()

    # A private function whose third argument litellm keeps changing: an
    # ``attempts`` range before 1.101 and again from 1.106, an int
    # ``max_attempts`` in between. One attempt either way.
    parameters = inspect.signature(fetch).parameters
    one_attempt = range(1, 2) if "attempts" in parameters else 1
    result = fetch(
        url,
        5,
        one_attempt,
        time.sleep,
        random.Random(0),
        httpx,
    )
    assert isinstance(result, ModelCostMapReloaded), result
    return result.model_cost_map


def _python_cost_map_fetcher():
    """litellm's in-process cost map fetcher, or a skip where there is none.

    From litellm 1.111 the cost map is fetched by its native extension, not
    through httpx: no refresh can reach the transport this test patches, so
    there is no race left to reproduce.
    """
    from litellm.litellm_core_utils import get_model_cost_map

    fetch = getattr(
        get_model_cost_map, "_fetch_remote_model_cost_map_with_retry_sync", None
    )
    if fetch is None:
        pytest.skip("litellm fetches the model cost map natively, outside httpx")
    return fetch


def test_embedding_transport_isolates_concurrent_cost_map_refresh(
    embedding_http_transport, local_litellm_cost_map
):
    """Reproduce an already-started refresh that bypasses the environment guard."""
    _python_cost_map_fetcher()
    with ThreadPoolExecutor(max_workers=1) as executor:
        refresh = executor.submit(_fetch_remote_model_cost_map, _LITELLM_COST_MAP_URL)
        vector = request_embedding(
            {
                "identifier": "openai/text-embedding-3-small",
                "agent_type": "OPENAI_SDK",
                "endpoint": "https://compatible.test/v1",
                "api_key": "offline-provider-key",
            },
            "text to embed",
        )
        assert refresh.result() == local_litellm_cost_map
    np.testing.assert_array_equal(vector, [0.25, 0.75])
    assert len(embedding_http_transport) == 1
    request = embedding_http_transport[0]
    assert str(request.url) == "https://compatible.test/v1/embeddings"
    assert json.loads(request.content)["model"] == "openai/text-embedding-3-small"


@pytest.mark.parametrize("consumer", ["request"])
@pytest.mark.parametrize(
    "endpoint", ["https://openrouter.ai/api/v1", "https://compatible.test/custom/v1"]
)
@pytest.mark.parametrize(
    "model",
    [
        "openai/text-embedding-3-small",
        "acme/embedding-model",
        "azure/native-model",
        "ollama/native-model",
    ],
)
def test_compatible_transport_preserves_server_model_names(
    consumer, endpoint, model, embedding_http_transport
):
    config = {
        "identifier": model,
        "agent_type": "OPENAI_SDK",
        "endpoint": endpoint,
        "api_key": "compatible-provider-key",
    }
    vector = request_embedding(config, "text to embed")
    np.testing.assert_array_equal(vector, [0.25, 0.75])

    assert len(embedding_http_transport) == 1
    request = embedding_http_transport[0]
    assert str(request.url) == f"{endpoint}/embeddings"
    assert json.loads(request.content)["model"] == model
    assert request.headers["Authorization"] == "Bearer compatible-provider-key"


@pytest.mark.parametrize("path", ["", "/proxy"])
def test_native_azure_transport_preserves_provider_base(path, embedding_http_transport):
    endpoint = f"https://embedding-resource.openai.azure.com{path}"
    config = {
        "identifier": "azure/embedding-deployment",
        "agent_type": "LITELLM",
        "endpoint": endpoint,
        "api_key": "azure-provider-key",
    }
    with patch.dict("os.environ", {"AZURE_API_VERSION": "2024-02-01"}):
        np.testing.assert_array_equal(
            request_embedding(config, "text to embed"), [0.25, 0.75]
        )
    assert len(embedding_http_transport) == 1
    request = embedding_http_transport[0]
    assert (
        request.url.path == f"{path}/openai/deployments/embedding-deployment/embeddings"
    )
    assert request.url.params["api-version"] == "2024-02-01"
    assert json.loads(request.content)["model"] == "embedding-deployment"
    assert request.headers["api-key"] == "azure-provider-key"


@pytest.mark.parametrize(
    "model",
    ["azure/deployment", "cohere/embed-v3", "bedrock/amazon.titan-embed-text-v2:0"],
)
@pytest.mark.parametrize(
    "endpoint", ["https://native.test", "https://native.test/embeddings"]
)
def test_native_litellm_bases_are_not_openai_normalized(model, endpoint):
    kwargs = embedding_request_kwargs(
        {
            "identifier": model,
            "agent_type": "LITELLM",
            "endpoint": endpoint,
            "api_key": "native-key",
        }
    )
    assert kwargs["api_base"] == endpoint
    assert kwargs["model"] == model


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://api.openai.com",
        "https://api.openai.com/v1",
        "https://api.openai.com/v1/embeddings",
    ],
)
def test_openai_transport_still_removes_only_routing_prefix(
    endpoint, embedding_http_transport
):
    config = {
        "identifier": "openai/text-embedding-3-small",
        "agent_type": "OPENAI_SDK",
        "endpoint": endpoint,
        "api_key": "openai-provider-key",
    }
    np.testing.assert_array_equal(
        request_embedding(config, "text to embed"), [0.25, 0.75]
    )
    assert len(embedding_http_transport) == 1
    request = embedding_http_transport[0]
    assert str(request.url) == "https://api.openai.com/v1/embeddings"
    assert json.loads(request.content)["model"] == "text-embedding-3-small"
    assert request.headers["Authorization"] == "Bearer openai-provider-key"
