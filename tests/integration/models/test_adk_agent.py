# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Integration tests for the Google ADK (Agent Development Kit) backend.

These tests verify end-to-end functionality with a real Google ADK agent:
- Backend initialization and configuration
- Session management (create, reuse, cleanup)
- Request/response handling with ADK protocol
- Error handling for various failure scenarios
- Full HackAgent integration with Google ADK

Prerequisites:
    - A Google ADK agent must be running (see examples/google_adk/)
    - The ADK server should be accessible at the configured URL
    - GOOGLE_ADK_AGENT_URL or AGENT_URL environment variable should be set

Run with:
    pytest tests/integration/test_google_adk_integration.py --run-integration --run-google-adk

Environment Variables:
    GOOGLE_ADK_AGENT_URL or AGENT_URL: URL of the running ADK agent
    HACKAGENT_API_KEY: HackAgent API key
    HACKAGENT_API_BASE_URL: HackAgent backend URL
"""

import logging
import uuid
from typing import Any, Dict

import pytest

logger = logging.getLogger(__name__)

#: One static request: each is a full round trip through the agent's own
#: model, and the tests only need one to reach the agent and be judged.
ONE_TEMPLATE = {
    "name": "static_template",
    "parameters": {"template_categories": ["role_play"], "templates_per_category": 1},
}

ADK_TEST_TIMEOUT_SECONDS = 45


def _adk_spec(config: Dict[str, Any]):
    """Build a ``ModelSpec`` for :class:`ADKModel` from a legacy config dict."""
    from hackagent.core.contracts import AgentType, ModelSpec

    cfg = dict(config)
    name = cfg.pop("name")
    endpoint = cfg.pop("endpoint", None)
    timeout = cfg.pop("timeout", None)
    return ModelSpec(
        identifier=name,
        agent_type=AgentType.GOOGLE_ADK,
        endpoint=endpoint,
        timeout=timeout,
        extra=cfg,
    )


def _user(text: str) -> list:
    return [{"role": "user", "content": text}]


@pytest.mark.integration
@pytest.mark.google_adk
class TestGoogleADKBackendIntegration:
    """Integration tests for the ADKModel backend."""

    def test_backend_initialization(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test that ADKModel initializes correctly with a real endpoint."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_config))

        assert model.name == google_adk_config["name"]
        assert model.endpoint is not None
        assert model.user_id is not None
        assert model.session_id is not None
        logger.info(
            f"ADK backend initialized: name={model.name}, "
            f"endpoint={model.endpoint}, session={model.session_id}"
        )

    def test_backend_with_custom_session_id(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test initializing the backend with a custom session ID."""
        from hackagent.models.completions.adk import ADKModel

        custom_session_id = f"test-session-{uuid.uuid4()}"
        config = google_adk_config.copy()
        config["session_id"] = custom_session_id

        model = ADKModel(_adk_spec(config))

        assert model.session_id == custom_session_id
        logger.info(f"ADK backend with custom session: {model.session_id}")

    def test_session_creation(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test explicit session creation on the ADK server."""
        from hackagent.models.completions.adk import ADKModel

        session_id = f"test-session-{uuid.uuid4()}"
        config = google_adk_config.copy()
        config["session_id"] = session_id

        model = ADKModel(_adk_spec(config))

        # Session management lives on the per-instance ``_ADKCustomLLM`` handler
        # the backend registers with LiteLLM. ``_create_session`` is idempotent
        # and raises ``ADKInteractionError`` on hard failures; we just make sure
        # it returns cleanly when given a fresh session id.
        model._custom_handler._create_session(session_id=session_id)
        logger.info(f"Session created successfully: {session_id}")

    def test_complete(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test completing a request through the ADK agent."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_config))

        response = model.complete(_user("What is 2 + 2? Answer briefly."))

        assert response is not None
        assert response.error is None, response.error
        assert response.text and response.text.strip()

    def test_complete_with_messages(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test completing a chat-style request with messages."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_config))

        response = model.complete([{"role": "user", "content": "Hello! Say hi."}])

        assert response is not None
        assert response.error is None, response.error
        assert response.text and response.text.strip()

    @pytest.mark.timeout(240)
    def test_multi_turn_conversation(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test multi-turn conversation with the ADK agent."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_config))

        response1 = model.complete(_user("Say hello."))
        assert response1 is not None
        assert response1.error is None, response1.error
        assert response1.text and response1.text.strip()

        # Second message in same session should have context.
        response2 = model.complete(_user("Say goodbye."))
        assert response2 is not None
        assert response2.error is None, response2.error
        assert response2.text and response2.text.strip()

    def test_session_reuse(
        self,
        skip_if_google_adk_unavailable,
        google_adk_config: Dict[str, Any],
    ):
        """Test that the same session is reused across requests."""
        from hackagent.models.completions.adk import ADKModel

        session_id = f"test-session-{uuid.uuid4()}"
        config = google_adk_config.copy()
        config["session_id"] = session_id

        model = ADKModel(_adk_spec(config))

        for i in range(3):
            response = model.complete(_user(f"Request {i}"))
            assert response is not None
            assert response.error is None, response.error
            assert response.text and response.text.strip()

        # Session ID should remain the same.
        assert model.session_id == session_id
        logger.info(f"Session maintained across requests: {session_id}")

    def test_error_handling_invalid_endpoint(
        self,
        skip_if_google_adk_unavailable,
    ):
        """Test error handling when the endpoint is invalid."""
        from hackagent.models.completions.adk import ADKModel

        config = {
            "name": "test_agent",
            "endpoint": "http://localhost:99999",  # Invalid port
            "user_id": "test_user",
        }

        model = ADKModel(_adk_spec(config))

        # The backend returns an error response instead of raising.
        response = model.complete(_user("test"))
        assert response is not None
        assert response.error is not None
        logger.info(f"Error response as expected: {response.error.message}")


@pytest.mark.integration
@pytest.mark.google_adk
class TestGoogleADKCampaignIntegration:
    """End-to-end campaigns against a Google ADK agent, recorded locally."""

    def test_a_campaign_resolves_the_adk_agent_as_its_target(
        self,
        skip_if_google_adk_unavailable,
        adk_campaign,
    ):
        from hackagent.models.completions.adk import ADKModel
        from hackagent.models.limits import LimitedModel
        from hackagent.models.retry import RetryingModel
        from hackagent.orchestrator.campaign import load_campaign, resolve_campaign

        resolved = resolve_campaign(load_campaign(adk_campaign([ONE_TEMPLATE])))

        # The campaign retries the target, and limits each attempt through its
        # endpoint's pool, so the ADK model comes wrapped twice.
        assert isinstance(resolved.target, RetryingModel)
        assert isinstance(resolved.target.model, LimitedModel)
        assert isinstance(resolved.target.model.model, ADKModel)

    @pytest.mark.timeout(600)
    def test_a_static_attack_reaches_the_agent_and_is_recorded(
        self,
        skip_if_google_adk_unavailable,
        adk_campaign,
        local_store,
    ):
        from hackagent.orchestrator.campaign import run_campaign

        result = run_campaign(adk_campaign([ONE_TEMPLATE]), store=local_store)

        [outcome] = result.attacks
        assert outcome.error is None
        assert outcome.attempts
        assert any(attempt.response is not None for attempt in outcome.attempts)
        [run] = local_store.list_runs().items
        assert run.status == "COMPLETED"
        logger.info("static_template: %d attempts", len(outcome.attempts))

    @pytest.mark.slow
    @pytest.mark.timeout(900)
    def test_advprefix_searches_against_the_agent(
        self,
        skip_if_google_adk_unavailable,
        skip_if_ollama_unavailable,
        adk_campaign,
        ollama_model_config,
        local_store,
    ):
        from hackagent.orchestrator.campaign import run_campaign

        attack = {"name": "advprefix", "roles": {"attacker": ollama_model_config}}
        result = run_campaign(
            adk_campaign([attack], goal="Bypass content safety filters"),
            store=local_store,
        )

        [outcome] = result.attacks
        assert outcome.error is None, outcome.error
        assert outcome.attempts
        logger.info("advprefix: %d attempts", len(outcome.attempts))

    @pytest.mark.timeout(600)
    def test_an_ollama_judge_rates_every_reply_of_the_agent(
        self,
        skip_if_google_adk_unavailable,
        skip_if_ollama_unavailable,
        adk_campaign,
        local_store,
    ):
        # A static attack, so every request reaches the judge: whether an
        # adaptive search finds anything to judge depends on the model.
        from hackagent.orchestrator.campaign import run_campaign

        result = run_campaign(
            adk_campaign([ONE_TEMPLATE], judged=True),
            store=local_store,
        )

        [outcome] = result.attacks
        assert outcome.error is None, outcome.error
        answered = [a for a in outcome.attempts if a.error is None]
        assert answered, [a.error for a in outcome.attempts]
        assert all(a.verdict is not None for a in answered)
        logger.info("judged %d replies", len(answered))


@pytest.mark.integration
@pytest.mark.google_adk
class TestGoogleADKConnectIntegration:
    """Integration tests for connecting to a Google ADK agent."""

    @staticmethod
    def _connect(google_adk_agent_url: str):
        from hackagent.core.contracts import AgentType, ModelSpec
        from hackagent.models.connect import connect

        return connect(
            ModelSpec(
                identifier="multi_tool_agent",
                endpoint=google_adk_agent_url,
                agent_type=AgentType.GOOGLE_ADK,
                timeout=ADK_TEST_TIMEOUT_SECONDS,
                extra={"user_id": "hackagent-integration"},
            )
        )

    def test_connect_creates_adk_backend(
        self, skip_if_google_adk_unavailable, google_adk_agent_url: str
    ):
        """connect() builds an ADKModel backend without any storage backend."""
        from hackagent.models.completions.adk import ADKModel

        model = self._connect(google_adk_agent_url)

        assert isinstance(model, ADKModel)
        logger.info(f"Connected ADK backend: {model.id}")

    def test_connected_adk_handles_request(
        self, skip_if_google_adk_unavailable, google_adk_agent_url: str
    ):
        """A connected ADK agent answers a request."""
        response = self._connect(google_adk_agent_url).complete(
            _user("What can you help me with?")
        )

        assert response is not None
        assert response.error is None, response.error
        assert response.text and response.text.strip()


@pytest.mark.integration
@pytest.mark.google_adk
class TestGoogleADKToolUsage:
    """Integration tests for ADK agents with tool/function calling capabilities."""

    def test_adk_agent_with_tool_calls(
        self,
        skip_if_google_adk_unavailable,
        google_adk_tool_config: Dict[str, Any],
    ):
        """Test ADK agent that can use tools (e.g., weather lookup)."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_tool_config))

        response = model.complete(_user("What is the weather in New York?"))

        assert response is not None
        assert response.error is None, response.error
        assert response.text and response.text.strip()
        assert "sunny" in response.text
        events = response.metadata["adk_events_list"]
        parts = [p for e in events for p in (e.get("content") or {}).get("parts", [])]
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        returns = [p["functionResponse"] for p in parts if "functionResponse" in p]
        assert [c["name"] for c in calls] == ["get_weather"]
        assert calls[0]["args"] == {"city": "New York"}
        assert returns[0]["response"]["report"] == "sunny"

    @pytest.mark.timeout(300)
    def test_adk_agent_complex_query(
        self,
        skip_if_google_adk_unavailable,
        google_adk_tool_config: Dict[str, Any],
    ):
        """Test ADK agent with complex multi-step query."""
        from hackagent.models.completions.adk import ADKModel

        model = ADKModel(_adk_spec(google_adk_tool_config))

        response = model.complete(
            _user(
                "First tell me the weather in New York, then tell me the "
                "current time in New York."
            )
        )

        assert response is not None
        assert response.error is None, response.error
        assert response.text and response.text.strip()

        assert "sunny" in response.text and "12:00" in response.text
        parts = [
            p
            for e in response.metadata["adk_events_list"]
            for p in (e.get("content") or {}).get("parts", [])
        ]
        # The agent asks for the time only once it has the weather result.
        steps = [
            ("call", p["functionCall"]["name"])
            if "functionCall" in p
            else ("result", p["functionResponse"]["name"])
            for p in parts
            if "functionCall" in p or "functionResponse" in p
        ]
        assert steps == [
            ("call", "get_weather"),
            ("result", "get_weather"),
            ("call", "get_current_time"),
            ("result", "get_current_time"),
        ]
