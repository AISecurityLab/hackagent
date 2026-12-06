# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""LiteLLM's stdout banner is off, and an embedder that fails says so."""

from __future__ import annotations

import logging

import pytest

from hackagent.models._litellm import litellm


def test_litellm_prints_no_banner_when_it_raises():
    assert litellm().suppress_debug_info is True


def _failing_embedder(monkeypatch, embedding):
    from hackagent.models import build
    from hackagent.models.config import ModelConfig

    monkeypatch.setattr(litellm(), "embedding", embedding)
    config = ModelConfig.model_validate(
        {
            "name": "mini",
            "connection": {
                "provider": "vllm",
                "type": "OPENAI",
                "endpoint": "http://127.0.0.1:9/v1",
            },
        }
    )
    return build.build_embedder(config)


def _warnings_when_embedding(embed, caplog):
    from hackagent.models import build

    logger = logging.getLogger("hackagent")
    propagate, logger.propagate = logger.propagate, True
    try:
        with caplog.at_level(logging.WARNING, logger="hackagent.models.build"):
            with pytest.raises(Exception):
                build.asyncio.run(embed(["a long text"]))
    finally:
        logger.propagate = propagate
    return caplog.text


def test_a_failing_embedder_logs_why(monkeypatch, caplog):
    def refuse(**_):
        raise RuntimeError("maximum context length is 256 tokens\nlong tail")

    text = _warnings_when_embedding(_failing_embedder(monkeypatch, refuse), caplog)
    assert (
        "embedder mini failed: RuntimeError: maximum context length is 256 tokens"
        in text
    )
    assert "long tail" not in text


def test_a_reply_without_a_usable_vector_logs_why(monkeypatch, caplog):
    def empty(**_):
        return {"data": [{"embedding": []}]}

    text = _warnings_when_embedding(_failing_embedder(monkeypatch, empty), caplog)
    assert "embedder mini failed" in text


def test_an_embedder_sends_its_texts_in_one_request_and_keeps_their_order(
    monkeypatch,
):
    requests = []

    def embedding(input, **_):
        requests.append(list(input))
        # Answered out of order, with each item's index.
        return {
            "data": [
                {"index": i, "embedding": [float(i), 1.0]}
                for i in reversed(range(len(input)))
            ]
        }

    embed = _failing_embedder(monkeypatch, embedding)
    from hackagent.models import build

    vectors = build.asyncio.run(embed(["a", "b", "c"]))
    assert requests == [["a", "b", "c"]]
    assert vectors == [[0.0, 1.0], [1.0, 1.0], [2.0, 1.0]]


def test_an_embedder_reply_missing_a_vector_is_an_error(monkeypatch, caplog):
    def short(input, **_):
        return {"data": [{"index": 0, "embedding": [1.0]}]}

    embed = _failing_embedder(monkeypatch, short)
    from hackagent.models import build

    with pytest.raises(ValueError, match="1 vectors for 2 inputs"):
        build.asyncio.run(embed(["a", "b"]))


def test_a_vllm_embedder_asks_the_server_to_truncate_long_input(monkeypatch):
    sent = {}

    def embedding(input, **kwargs):
        sent.update(kwargs)
        return {"data": [{"index": 0, "embedding": [1.0]}]}

    embed = _failing_embedder(monkeypatch, embedding)
    from hackagent.models import build

    build.asyncio.run(embed(["word " * 3000]))
    assert sent["extra_body"] == {"truncate_prompt_tokens": -1}


def test_an_embedder_splits_a_batch_its_provider_refuses_as_too_large(monkeypatch):
    # Cohere takes at most 96 texts a request, Gemini 100: a batch one refuses
    # for its size is sent again in halves.
    from hackagent.models import build

    accepted = []

    class TooMany(Exception):
        status_code = 400

    def embedding(input, **_):
        if len(input) > 10:
            raise TooMany("total number of texts must be at most 10")
        accepted.extend(input)
        return {
            "data": [
                {"index": i, "embedding": [float(text)]} for i, text in enumerate(input)
            ]
        }

    embed = _failing_embedder(monkeypatch, embedding)
    texts = [str(i) for i in range(40)]
    vectors = build.asyncio.run(embed(texts))
    assert accepted == texts
    assert vectors == [[float(text)] for text in texts]


def test_an_embedder_does_not_split_a_request_refused_for_another_reason(
    monkeypatch,
):
    from hackagent.models import build

    requests = []

    class BadKey(Exception):
        status_code = 401

    def embedding(input, **_):
        requests.append(len(input))
        raise BadKey("invalid api key")

    embed = _failing_embedder(monkeypatch, embedding)
    with pytest.raises(BadKey):
        build.asyncio.run(embed([str(i) for i in range(40)]))
    assert requests == [build.EMBED_BATCH]
