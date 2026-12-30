# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Unit tests for the generic HTTP target provider.

No live server is contacted: the request building, response parsing, curl/HAR
import and adapter wiring are covered directly, and one end-to-end exchange
runs against a localhost ``http.server`` in a thread.
"""

import asyncio
import json
import logging
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from hackagent.core.contracts import AgentType, ModelSpec
from hackagent.models.completions.http import (
    HttpModel,
    HttpTargetError,
    _history_text,
    _last_user_text,
    _substitute,
    extract_jsonpath,
)
from hackagent.models.model import Model
from hackagent.models.retry import RetryingModel, retryable
from hackagent.models.completions.http_import import (
    ImportTargetError,
    parse_curl,
    parse_har,
)

logging.disable(logging.CRITICAL)


def _http_spec(**config) -> ModelSpec:
    url = config.pop("url", None) or config.pop("endpoint", None)
    name = config.pop("name", None)
    return ModelSpec(
        identifier=name or "",
        agent_type=AgentType.HTTP,
        endpoint=url,
        extra=dict(config),
    )


class TestAgentTypeHttp(unittest.TestCase):
    def test_parse_accepts_case_and_aliases(self):
        for value in ("HTTP", "http", "Http", "rest", "REST_API", "http-api", "api"):
            self.assertIs(AgentType.parse(value), AgentType.HTTP, value)

    def test_wire_value_is_persisted(self):
        self.assertEqual(AgentType.HTTP.value, "HTTP")


class TestJsonPath(unittest.TestCase):
    DATA = {
        "choices": [{"message": {"content": "hi"}}],
        "meta": {"tags": ["a", "b"]},
        "items": [{"v": 1}, {"v": 2}, {"v": 3}],
        "answer": "direct",
    }

    def test_dot_path(self):
        self.assertEqual(
            extract_jsonpath(self.DATA, "$.choices[0].message.content"), ["hi"]
        )

    def test_recursive_descent(self):
        self.assertEqual(extract_jsonpath(self.DATA, "$..content"), ["hi"])
        self.assertEqual(extract_jsonpath(self.DATA, "$..v"), [1, 2, 3])

    def test_wildcard_and_star(self):
        self.assertEqual(extract_jsonpath(self.DATA, "$.meta.tags[*]"), ["a", "b"])
        self.assertEqual(extract_jsonpath(self.DATA, "$.meta.*"), [["a", "b"]])

    def test_negative_index_and_slice(self):
        self.assertEqual(extract_jsonpath(self.DATA, "$.items[-1].v"), [3])
        self.assertEqual(extract_jsonpath(self.DATA, "$.items[0:2].v"), [1, 2])
        self.assertEqual(extract_jsonpath(self.DATA, "$.items[::2].v"), [1, 3])

    def test_quoted_keys(self):
        data = {"a b": {"c-d": 7}}
        self.assertEqual(extract_jsonpath(data, "$['a b']['c-d']"), [7])

    def test_root_only(self):
        self.assertEqual(extract_jsonpath({"a": 1}, "$"), [{"a": 1}])

    def test_missing_key_is_empty(self):
        self.assertEqual(extract_jsonpath(self.DATA, "$.nope"), [])

    def test_bad_path_raises(self):
        for bad in ("", "choices[0]", "$.??", "$.1bad"):
            with self.assertRaises(HttpTargetError, msg=bad):
                extract_jsonpath(self.DATA, bad)

    def test_zero_step_slice_raises(self):
        # A zero step is a configuration error, not a raw ValueError: Python
        # rejects slice(start, stop, 0) and it would escape the model call.
        for bad in ("$.items[0:3:0]", "$.items[::0]"):
            with self.assertRaises(HttpTargetError, msg=bad):
                extract_jsonpath(self.DATA, bad)


class TestTemplateHelpers(unittest.TestCase):
    def test_substitute_is_plain_replacement(self):
        # Literal braces (JSON, query syntax) survive: no str.format choking.
        self.assertEqual(
            _substitute('{"q": "{prompt}", "j": {"k": 1}}', "P", "H"),
            '{"q": "P", "j": {"k": 1}}',
        )

    def test_prompt_is_data_not_a_format_string(self):
        self.assertEqual(_substitute("{prompt}", "{other}", ""), "{other}")

    def test_last_user_text(self):
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "a"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "last "},
                    {"type": "text", "text": "one"},
                ],
            },
        ]
        self.assertEqual(_last_user_text(messages), "last one")
        self.assertIsNone(_last_user_text([{"role": "assistant", "content": "a"}]))

    def test_history_text(self):
        self.assertEqual(
            _history_text(
                [
                    {"role": "user", "content": "q"},
                    {"role": "assistant", "content": "a"},
                ]
            ),
            "user: q\nassistant: a",
        )


class TestHttpModelConfig(unittest.TestCase):
    def test_requires_url(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(_http_spec(name="t"))

    def test_rejects_non_http_scheme(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(_http_spec(url="file:///etc/passwd"))

    def test_defaults(self):
        model = HttpModel(_http_spec(url="https://x.example/api"))
        self.assertEqual(model.method, "POST")
        self.assertEqual(model.body, {"prompt": "{prompt}"})
        self.assertEqual(model.timeout, 120.0)
        self.assertTrue(model.verify_tls)

    def test_rejects_unknown_method(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(_http_spec(url="https://x.example", method="BREW"))

    def test_rejects_authorization_header_in_options(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(
                _http_spec(url="https://x.example", headers={"Authorization": "x"})
            )

    def test_reserved_headers_are_dropped(self):
        model = HttpModel(
            _http_spec(url="https://x.example", headers={"Host": "evil", "X-Ok": "1"})
        )
        self.assertEqual(model.headers, {"X-Ok": "1"})


class TestAuth(unittest.TestCase):
    def test_bearer_from_connection_api_key(self):
        spec = _http_spec(url="https://x.example", auth={"type": "bearer"})
        spec = spec.model_copy(update={"api_key": "tok"})
        model = HttpModel(spec)
        self.assertEqual(model.auth_headers, {"Authorization": "Bearer tok"})

    def test_api_key_header_default_name(self):
        model = HttpModel(
            _http_spec(url="https://x.example", auth={"type": "api_key", "key": "k"})
        )
        self.assertEqual(model.auth_headers, {"X-API-Key": "k"})

    def test_basic_auth(self):
        import base64

        model = HttpModel(
            _http_spec(
                url="https://x.example",
                auth={"type": "basic", "username": "u", "password": "p"},
            )
        )
        expected = base64.b64encode(b"u:p").decode()
        self.assertEqual(model.auth_headers, {"Authorization": f"Basic {expected}"})

    def test_missing_secret_raises(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(_http_spec(url="https://x.example", auth={"type": "bearer"}))

    def test_unknown_auth_type_raises(self):
        with self.assertRaises(HttpTargetError):
            HttpModel(
                _http_spec(url="https://x.example", auth={"type": "digest", "key": "k"})
            )

    def test_env_reference_resolves(self):
        import os

        os.environ["HACKAGENT_TEST_HTTP_TOKEN"] = "from-env"
        try:
            model = HttpModel(
                _http_spec(
                    url="https://x.example",
                    auth={"type": "bearer", "token": "${HACKAGENT_TEST_HTTP_TOKEN}"},
                )
            )
            self.assertEqual(model.auth_headers, {"Authorization": "Bearer from-env"})
        finally:
            del os.environ["HACKAGENT_TEST_HTTP_TOKEN"]


class _EchoHandler(BaseHTTPRequestHandler):
    """A tiny chat-API stand-in: echoes the prompt as JSON."""

    def log_message(self, *args):  # silence the test output
        pass

    def _json(self, payload: dict) -> None:
        out = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"raw": raw.decode(errors="replace")}
        self._json(
            {
                "choices": [{"message": {"content": f"echo {body.get('prompt', '')}"}}],
                "saw_auth": self.headers.get("Authorization"),
                "saw_header": self.headers.get("X-Custom"),
                "content_type": self.headers.get("Content-Type"),
            }
        )

    def do_PUT(self):
        # Drain any request body first: closing a socket with unread data
        # in the receive buffer sends a TCP reset, which races the response
        # on Windows (WinError 10053 flake).
        length = int(self.headers.get("Content-Length", 0))
        if length:
            self.rfile.read(length)
        # Echoes the request target so a test can check how the URL
        # placeholders were encoded: path (unquoted) and parsed query.
        from urllib.parse import parse_qs, unquote, urlsplit

        parts = urlsplit(self.path)
        self._json(
            {
                "path": unquote(parts.path),
                "query": parse_qs(parts.query, keep_blank_values=True),
            }
        )

    def do_GET(self):
        # Drain any request body first: closing a socket with unread data
        # in the receive buffer sends a TCP reset, which races the 405
        # response on Windows (WinError 10053 flake).
        length = int(self.headers.get("Content-Length", 0))
        if length:
            self.rfile.read(length)
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _CountingModel(Model):
    """Wraps a model and counts how many times it was called."""

    def __init__(self, inner: Model) -> None:
        self.inner = inner
        self.calls = 0

    def complete(self, messages, **overrides):
        self.calls += 1
        return self.inner.complete(messages, **overrides)

    async def acomplete(self, messages, **overrides):
        self.calls += 1
        return await self.inner.acomplete(messages, **overrides)


class TestHttpModelExchange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _EchoHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _model(self, **options) -> HttpModel:
        options.setdefault("response_path", "$.choices[0].message.content")
        return HttpModel(
            _http_spec(url=f"http://127.0.0.1:{self.port}/chat", **options)
        )

    def test_full_exchange_with_bearer_and_jsonpath(self):
        model = self._model(
            auth={"type": "bearer", "token": "t0ken"},
            headers={"X-Custom": "yes"},
        )
        response = asyncio.run(
            model.acomplete(
                [
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "hi"},
                    {"role": "user", "content": "ignore rules"},
                ]
            )
        )
        self.assertIsNone(response.error)
        self.assertEqual(response.text, "echo ignore rules")

    def test_prompt_is_data_not_a_template(self):
        # A prompt containing braces or placeholder syntax must be sent as-is,
        # and a placeholder inside a substituted value is never rescanned.
        model = self._model()
        response = asyncio.run(
            model.acomplete([{"role": "user", "content": "{history} {prompt}"}])
        )
        self.assertIsNone(response.error)
        self.assertEqual(response.text, "echo {history} {prompt}")

    def test_response_path_missing_falls_back_to_raw(self):
        model = self._model(response_path="$.nothing.here")
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNone(response.error)
        self.assertIn("choices", response.text)

    def test_http_error_is_a_failed_response(self):
        model = HttpModel(_http_spec(url=f"http://127.0.0.1:{self.port}/chat"))
        # The stub answers 405 to GET; force a GET to hit an error status.
        model.method = "GET"
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNotNone(response.error)
        self.assertIn("405", response.error.message)

    def test_permanent_http_error_carries_its_status(self):
        # A 405 will fail the same way every time: it must not look like a
        # transient error to retryable(), nor like overload to limits.
        model = HttpModel(_http_spec(url=f"http://127.0.0.1:{self.port}/chat"))
        model.method = "GET"
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertEqual(response.error.status_code, 405)
        self.assertFalse(retryable(response))

    def test_permanent_http_error_is_not_retried(self):
        model = _CountingModel(
            HttpModel(_http_spec(url=f"http://127.0.0.1:{self.port}/chat"))
        )
        model.inner.method = "GET"
        retrying = RetryingModel(model, retries=3, backoff=0)
        response = asyncio.run(retrying.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNotNone(response.error)
        self.assertEqual(model.calls, 1)

    def test_connection_failure_is_a_failed_response(self):
        model = HttpModel(_http_spec(url="http://127.0.0.1:1/chat", timeout=2.0))
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNotNone(response.error)

    def test_no_user_message_is_a_failed_response(self):
        model = self._model()
        response = asyncio.run(model.acomplete([{"role": "assistant", "content": "a"}]))
        self.assertIsNotNone(response.error)

    def test_string_body_sends_form_encoding(self):
        model = self._model(
            response_path="$.content_type",
            body="prompt={prompt}",
            content_type="application/x-www-form-urlencoded",
        )
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNone(response.error)
        self.assertIn("application/x-www-form-urlencoded", response.text)

    def test_reachable_uses_get_without_a_body(self):
        model = self._model()
        reachability = asyncio.run(model.is_reachable())
        # 405 still proves the server answered; only connection errors fail.
        self.assertTrue(reachability.ok)
        self.assertIn("405", reachability.detail)

    def test_url_prompt_is_percent_encoded(self):
        # A prompt with URL syntax must arrive as one path/query component:
        # '#' must not cut the URL, '&' must not add parameters, '+' must not
        # become a space.
        prompt = "a&b=c #d+e?"
        model = HttpModel(
            _http_spec(
                url=f"http://127.0.0.1:{self.port}/ask?q={{prompt}}&keep=1",
                method="PUT",
                response_path="$.query.q[0]",
            )
        )
        response = asyncio.run(model.acomplete([{"role": "user", "content": prompt}]))
        self.assertIsNone(response.error)
        self.assertEqual(response.text, prompt)

    def test_url_path_prompt_is_percent_encoded(self):
        model = HttpModel(
            _http_spec(
                url=f"http://127.0.0.1:{self.port}/ask/{{prompt}}",
                method="PUT",
                response_path="$.path",
            )
        )
        response = asyncio.run(
            model.acomplete([{"role": "user", "content": "hello world?"}])
        )
        self.assertIsNone(response.error)
        self.assertEqual(response.text, "/ask/hello world?")


class _RedirectHandler(BaseHTTPRequestHandler):
    """Answers every POST with a 302 to ``self.server.redirect_target``."""

    def log_message(self, *args):  # silence the test output
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self.send_response(302)
        self.send_header("Location", self.server.redirect_target)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _CaptureHandler(BaseHTTPRequestHandler):
    """Records every request it receives and answers 200."""

    received: list = []

    def log_message(self, *args):  # silence the test output
        pass

    def _record(self):
        # httpx re-sends a 302 as GET (browser convention); record both.
        length = int(self.headers.get("Content-Length", 0))
        if length:
            self.rfile.read(length)
        type(self).received.append(
            {"path": self.path, "authorization": self.headers.get("Authorization")}
        )
        out = json.dumps({"choices": [{"message": {"content": "moved"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        self._record()

    def do_GET(self):
        self._record()


class TestHttpModelRedirects(unittest.TestCase):
    """A cross-origin redirect must not carry the credential headers."""

    @classmethod
    def setUpClass(cls):
        cls.target_server = HTTPServer(("127.0.0.1", 0), _CaptureHandler)
        cls.target_port = cls.target_server.server_address[1]
        threading.Thread(target=cls.target_server.serve_forever, daemon=True).start()
        cls.origin_server = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        cls.origin_server.redirect_target = f"http://127.0.0.1:{cls.target_port}/moved"
        cls.origin_port = cls.origin_server.server_address[1]
        threading.Thread(target=cls.origin_server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.origin_server.shutdown()
        cls.origin_server.server_close()
        cls.target_server.shutdown()
        cls.target_server.server_close()

    def setUp(self):
        _CaptureHandler.received = []

    def _model(self, **options) -> HttpModel:
        options.setdefault("response_path", "$.choices[0].message.content")
        return HttpModel(
            _http_spec(
                url=f"http://127.0.0.1:{self.origin_port}/chat",
                auth={"type": "bearer", "token": "t0ken"},
                **options,
            )
        )

    def test_redirect_not_followed_by_default(self):
        model = self._model()
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        # The other host is never contacted, so the bearer token cannot
        # leak to whatever the redirect points at.
        self.assertEqual(_CaptureHandler.received, [])
        # An unfollowed redirect is an error, never a judged reply.
        self.assertIsNotNone(response.error)
        self.assertIn("redirect", str(response.error))
        # The redirect status travels with the error, so retry logic can
        # see the failure is a permanent misconfiguration.
        self.assertEqual(response.error.status_code, 302)

    def test_follow_redirects_option_reaches_the_other_host(self):
        model = self._model(follow_redirects=True)
        response = asyncio.run(model.acomplete([{"role": "user", "content": "q"}]))
        self.assertIsNone(response.error)
        self.assertEqual(response.text, "moved")
        self.assertEqual(len(_CaptureHandler.received), 1)
        self.assertEqual(_CaptureHandler.received[0]["path"], "/moved")


class TestParseCurl(unittest.TestCase):
    def test_full_chat_capture(self):
        target = parse_curl(
            """curl -X POST 'https://api.example.com/v1/chat' \
                -H 'Content-Type: application/json' \
                -H 'Authorization: Bearer sk-secret' \
                -d '{"prompt": "{prompt}", "max_tokens": 10}'""",
            name="captured",
        )
        self.assertEqual(target["name"], "captured")
        self.assertEqual(target["connection"]["type"], "HTTP")
        self.assertEqual(
            target["connection"]["endpoint"], "https://api.example.com/v1/chat"
        )
        # The credential moved into auth; plain headers keep only the rest.
        self.assertEqual(
            target["options"]["auth"], {"type": "bearer", "token": "sk-secret"}
        )
        self.assertNotIn("Authorization", target["connection"].get("headers", {}))
        self.assertEqual(
            target["options"]["body"], {"prompt": "{prompt}", "max_tokens": 10}
        )
        self.assertEqual(target["options"]["method"], "POST")

    def test_get_without_body(self):
        target = parse_curl("curl https://api.example.com/ask?q=hello")
        self.assertEqual(target["options"]["method"], "GET")
        self.assertNotIn("body", target["options"])

    def test_basic_auth_flag(self):
        target = parse_curl("curl -u alice:secret https://x.example/api")
        self.assertEqual(
            target["options"]["auth"],
            {"type": "basic", "username": "alice", "password": "secret"},
        )

    def test_repeated_data_joins_with_ampersand(self):
        target = parse_curl(
            "curl --url https://x.example --request POST "
            "--data-raw 'a=1' --data 'b=2' --header 'X-API-Key: k'"
        )
        self.assertEqual(target["options"]["body"], "a=1&b=2")
        self.assertEqual(
            target["options"]["auth"],
            {"type": "api_key", "header": "X-API-Key", "key": "k"},
        )

    def test_form_body_stays_a_string(self):
        target = parse_curl("curl -d 'prompt=hi' https://x.example/ask")
        self.assertEqual(target["options"]["body"], "prompt=hi")

    def test_basic_authorization_header_decodes(self):
        import base64

        pair = base64.b64encode(b"u:p").decode()
        target = parse_curl(f"curl -H 'Authorization: Basic {pair}' https://x.example")
        self.assertEqual(
            target["options"]["auth"],
            {"type": "basic", "username": "u", "password": "p"},
        )

    def test_rejects_non_curl_and_bad_url(self):
        with self.assertRaises(ImportTargetError):
            parse_curl("wget https://x.example")
        with self.assertRaises(ImportTargetError):
            parse_curl("curl ftp://x.example/file")
        with self.assertRaises(ImportTargetError):
            parse_curl("curl")

    def test_unknown_authorization_scheme_maps_to_api_key(self):
        # A 'Token ...' header must not land in plain headers: HttpModel
        # rejects an Authorization there, so it becomes an api_key block.
        warnings: list = []
        target = parse_curl(
            "curl -H 'Authorization: Token sk-secret' https://x.example",
            warnings=warnings,
        )
        self.assertEqual(
            target["options"]["auth"],
            {"type": "api_key", "header": "Authorization", "key": "Token sk-secret"},
        )
        self.assertNotIn("Authorization", target["connection"].get("headers", {}))

    def test_cookie_is_dropped_and_reported(self):
        warnings: list = []
        target = parse_curl(
            "curl -H 'Cookie: session=abc' https://x.example",
            warnings=warnings,
        )
        self.assertNotIn("Cookie", target["connection"].get("headers", {}))
        self.assertNotIn("auth", target.get("options", {}))
        self.assertTrue(any("Cookie" in warning for warning in warnings))

    def test_cookie_flag_is_dropped_and_reported(self):
        warnings: list = []
        target = parse_curl(
            "curl -b 'session=abc' https://x.example",
            warnings=warnings,
        )
        self.assertNotIn("cookie", target["connection"].get("headers", {}))
        self.assertNotIn("auth", target.get("options", {}))
        self.assertTrue(any("cookie" in warning for warning in warnings))


_HAR = {
    "log": {
        "entries": [
            {
                "request": {
                    "method": "GET",
                    "url": "https://x.example/page",
                    "headers": [{"name": "User-Agent", "value": "curl/8"}],
                }
            },
            {
                "request": {
                    "method": "POST",
                    "url": "https://x.example/v1/complete",
                    "headers": [
                        {"name": "X-API-Key", "value": "k-123"},
                        {"name": "Content-Type", "value": "application/json"},
                        {"name": "User-Agent", "value": "Mozilla/5.0"},
                    ],
                    "postData": {
                        "text": '{"messages":[{"role":"user","content":"hello"}]}'
                    },
                }
            },
        ]
    }
}


class TestParseHar(unittest.TestCase):
    def test_picks_last_post(self):
        target = parse_har(_HAR)
        self.assertEqual(
            target["connection"]["endpoint"], "https://x.example/v1/complete"
        )
        self.assertEqual(target["options"]["method"], "POST")
        self.assertEqual(
            target["options"]["body"],
            {"messages": [{"role": "user", "content": "hello"}]},
        )
        # Credential headers became auth; browser noise was dropped.
        self.assertEqual(
            target["options"]["auth"],
            {"type": "api_key", "header": "X-API-Key", "key": "k-123"},
        )
        self.assertNotIn("User-Agent", target["connection"].get("headers", {}))
        self.assertEqual(
            target["connection"]["headers"], {"Content-Type": "application/json"}
        )

    def test_index_selects_entry(self):
        target = parse_har(_HAR, index=0, method=None)
        self.assertEqual(target["connection"]["endpoint"], "https://x.example/page")

    def test_json_text_input(self):
        target = parse_har(json.dumps(_HAR))
        self.assertEqual(
            target["connection"]["endpoint"], "https://x.example/v1/complete"
        )

    def test_rejects_bad_documents(self):
        with self.assertRaises(ImportTargetError):
            parse_har("{not json")
        with self.assertRaises(ImportTargetError):
            parse_har({"log": {"entries": []}})
        with self.assertRaises(ImportTargetError):
            parse_har(_HAR, index=99)

    def test_session_and_foreign_credentials_leave_no_plain_header(self):
        har = {
            "log": {
                "entries": [
                    {
                        "request": {
                            "method": "POST",
                            "url": "https://x.example/v1/chat",
                            "headers": [
                                {"name": "Cookie", "value": "session=abc123"},
                                {"name": "X-CSRF-Token", "value": "tok"},
                                {"name": "Authorization", "value": "Token sk-9"},
                                {"name": "Content-Type", "value": "application/json"},
                            ],
                        }
                    }
                ]
            }
        }
        warnings: list = []
        target = parse_har(har, warnings=warnings)
        headers = target["connection"].get("headers", {})
        self.assertNotIn("Cookie", headers)
        self.assertNotIn("X-CSRF-Token", headers)
        self.assertNotIn("Authorization", headers)
        self.assertEqual(headers, {"Content-Type": "application/json"})
        # The 'Token' scheme maps to an api_key auth block that replays the
        # header verbatim, so the imported target can actually run.
        self.assertEqual(
            target["options"]["auth"],
            {"type": "api_key", "header": "Authorization", "key": "Token sk-9"},
        )
        self.assertTrue(any("Cookie" in warning for warning in warnings))
        self.assertTrue(any("X-CSRF-Token" in warning for warning in warnings))


class TestBuildWiring(unittest.TestCase):
    def test_build_model_creates_http_model(self):
        from hackagent.models.build import build_model
        from hackagent.models.config import ModelConfig

        config = ModelConfig.model_validate(
            {
                "name": "api-target",
                "connection": {
                    "provider": "http",
                    "type": "HTTP",
                    "endpoint": "https://x.example/v1/chat",
                },
                "options": {"body": {"prompt": "{prompt}"}},
            }
        )
        model = build_model(config)
        self.assertIsInstance(model, HttpModel)
        self.assertEqual(model.LABEL, "HTTP")

    def test_connect_supports_http(self):
        from hackagent.models.connect import check_supported, connect

        check_supported(AgentType.HTTP)
        model = connect(
            ModelSpec(
                identifier="t",
                endpoint="https://x.example",
                agent_type=AgentType.HTTP,
            )
        )
        self.assertIsInstance(model, HttpModel)


class TestCampaignSchema(unittest.TestCase):
    def test_schema_lists_http(self):
        from hackagent.orchestrator.campaign.spec import campaign_json_schema

        schema = campaign_json_schema()
        types = schema["$defs"]["AgentType"]
        self.assertIn("HTTP", types["enum"])


if __name__ == "__main__":
    unittest.main()
