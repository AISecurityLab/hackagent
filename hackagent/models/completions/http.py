# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The ``http`` provider — red-teams any HTTP/REST API with a request template.

Where the ``web`` provider drives a live browser page, ``http`` speaks straight
to the API behind it: one request template (method, URL, headers, body) with a
``{prompt}`` placeholder, sent over ``httpx``, with the reply read back through
a JSONPath expression. It targets whatever answers HTTP — a chat-completions
clone, a bespoke ``/ask`` endpoint, an internal agent API — and supports the
auth shapes such endpoints use: bearer tokens, API-key headers, HTTP basic.

Everything the request needs is configured in the target's ``options``:

- ``method``: HTTP method, default ``POST``.
- ``body``: request-body template. A mapping is sent as JSON; a string is sent
  as-is with the given ``content_type`` (default ``application/json``). Both
  substitute ``{prompt}`` (the latest user message) and ``{history}`` (the
  conversation so far, one ``role: text`` line per turn). Default
  ``{"prompt": "{prompt}"}``.
- ``headers``: extra request headers (values are templates too).
- ``auth``: ``{"type": "bearer", "token": ...}``,
  ``{"type": "api_key", "header": "X-API-Key", "key": ...}`` or
  ``{"type": "basic", "username": ..., "password": ...}``. Secrets accept
  ``${ENV_VAR}`` references; never store a literal secret in a campaign file.
- ``response_path``: a JSONPath expression selecting the reply in a JSON
  response, e.g. ``$.choices[0].message.content`` or ``$..answer``. Supported
  subset: ``$``, ``.key``, ``..key``, ``.*``, ``[*]``, ``[n]``, ``[a:b:c]``
  and quoted keys. Without it, or when the path matches nothing, the raw
  response body is used as the reply.
- ``verify_tls`` (default true), ``timeout`` (seconds, default 120) and
  ``follow_redirects`` (default false).

The URL and query string also substitute ``{prompt}``/``{history}``, so a
target that takes its input in the path or query works too; a value
substituted into the URL is percent-encoded, so an ``&``, ``#`` or ``+`` in
the prompt cannot reshape the request.

Requests are one-per-call; redirects are not followed by default, so the
credential headers never leave the configured host. Set
``follow_redirects: true`` to opt in. TLS verification is on by default and
only ``http``/``https`` URLs are accepted. Like the other
gap-filler providers this is a native :class:`Model` backend, so the campaign
runner, attacks and judges use it through the same ``acomplete`` interface as
any chat model.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote, urlparse
from uuid import uuid4

from hackagent.core.contracts import ModelSpec
from hackagent.core.credentials import resolve_api_key
from hackagent.core.logging import get_logger
from hackagent.models.model import Model, Reachability
from hackagent.models.response import ModelResponse


class HttpTargetError(Exception):
    """HTTP-target configuration or interaction issues.

    When the error came from an HTTP reply, ``status_code`` carries that
    reply's status, so retry and limit logic can tell a permanent failure
    (a 400, 401 or 404) from a transient one.
    """

    #: The reply's HTTP status, when this error came from one.
    status_code: Optional[int] = None

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


#: Headers a request template should not set by hand; httpx owns these.
_RESERVED_HEADERS = frozenset(
    {"host", "content-length", "connection", "transfer-encoding", "accept-encoding"}
)


# ---- JSONPath (subset) ----------------------------------------------------

#: One JSONPath segment: ``.key``, ``..key``, ``.*``, ``..*``, ``['k']``,
#: ``["k"]``, ``[n]``, ``[*]``, ``[a:b:c]``.
_SEGMENT = re.compile(
    r"""
      \.\.(?P<rstar>\*)
    | \.\.(?P<rname>[A-Za-z_$][\w$-]*)
    | \.(?P<wildcard>\*)
    | \.(?P<name>[A-Za-z_$][\w$-]*)
    | \[\s*(?P<quoted>'[^']*'|"[^"]*")\s*\]
    | \[\s*(?P<slice>-?\d*(?::[+-]?\d*(?::[+-]?\d*)?)|\*|-?\d+)\s*\]
    """,
    re.VERBOSE,
)


def extract_jsonpath(data: Any, path: str) -> List[Any]:
    """Evaluate the supported JSONPath subset against ``data``.

    Returns every value the path matches, in document order. Raises
    :class:`HttpTargetError` on a path it cannot parse, so a typo surfaces as
    a configuration error instead of a silently empty reply.
    """
    path = (path or "").strip()
    if not path:
        raise HttpTargetError("response_path is empty")
    if path[0] not in "$@":
        raise HttpTargetError(
            f"response_path {path!r} must start with '$' (the response root)"
        )
    rest = path[1:]
    matches: List[Any] = [data]
    position = 0
    while position < len(rest):
        match = _SEGMENT.match(rest, position)
        if match is None:
            raise HttpTargetError(
                f"response_path {path!r}: cannot parse the segment at "
                f"position {position} ({rest[position:]!r})"
            )
        position = match.end()
        matches = _apply_segment(matches, match)
    return matches


def _apply_segment(values: List[Any], match: re.Match) -> List[Any]:
    """One parsed segment applied to every value collected so far."""
    rstar = match.group("rstar") is not None
    rname = match.group("rname")
    wildcard = rstar or match.group("wildcard") is not None
    name = rname if rname is not None else match.group("name")
    quoted = match.group("quoted")
    bracket = match.group("slice")

    if rstar or rname is not None:
        # ``..key`` / ``..*``: the segment applied to the value and to every
        # descendant, depth-first in document order.
        out: List[Any] = []
        for value in values:
            for node in _walk(value):
                out.extend(_one_segment(node, name, quoted, bracket, wildcard))
        return out
    out = []
    for value in values:
        out.extend(_one_segment(value, name, quoted, bracket, wildcard))
    return out


def _walk(value: Any):
    """Yield ``value`` and every descendant container, depth-first."""
    yield value
    if isinstance(value, Mapping):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _one_segment(
    value: Any,
    name: Optional[str],
    quoted: Optional[str],
    bracket: Optional[str],
    wildcard: bool,
) -> List[Any]:
    if wildcard:
        return _children(value)
    if name is not None:
        return [value[name]] if isinstance(value, Mapping) and name in value else []
    if quoted is not None:
        key = quoted[1:-1]
        return [value[key]] if isinstance(value, Mapping) and key in value else []
    if bracket is not None:
        if bracket == "*":
            return _children(value)
        if ":" in bracket:
            return _slice(value, bracket)
        try:
            index = int(bracket)
        except ValueError:
            return []
        if isinstance(value, list) and -len(value) <= index < len(value):
            return [value[index]]
        if isinstance(value, Mapping):
            key = str(index)
            return [value[key]] if key in value else []
    return []


def _children(value: Any) -> List[Any]:
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, list):
        return list(value)
    return []


def _slice(value: Any, expression: str) -> List[Any]:
    if not isinstance(value, list):
        return []
    parts = expression.split(":")
    bounds: List[Optional[int]] = [int(part) if part else None for part in parts]
    while len(bounds) < 3:
        bounds.append(None)
    start, stop, step = bounds
    if step == 0:
        # Python rejects slice(start, stop, 0) with a ValueError that would
        # escape the model call; keep it a configuration error instead.
        raise HttpTargetError(
            f"response_path slice step cannot be zero ([{expression}])"
        )
    return value[slice(start, stop, step)]


def _reply_from_matches(matches: Sequence[Any]) -> Optional[str]:
    """Render JSONPath matches as the reply text, or ``None`` for no match."""
    if not matches:
        return None
    if len(matches) == 1:
        value = matches[0]
        if isinstance(value, str):
            return value
        if value is None:
            return None
        if isinstance(value, (Mapping, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)
    lines = []
    for value in matches:
        if isinstance(value, str):
            lines.append(value)
        elif value is not None:
            lines.append(json.dumps(value, ensure_ascii=False))
    return "\n".join(lines)


# ---- auth ------------------------------------------------------------------


def _auth_headers(auth: Any, api_key: Optional[str]) -> Dict[str, str]:
    """The ``Authorization``/API-key headers one ``auth`` block describes."""
    if auth is None:
        return {}
    if isinstance(auth, str):
        auth = {"type": auth}
    if not isinstance(auth, Mapping):
        raise HttpTargetError(
            "options.auth must be a mapping (type/token/header/username/password)"
        )
    kind = str(auth.get("type") or "").strip().lower().replace("-", "_")
    if kind == "bearer":
        token = auth.get("token") or api_key
        if not token:
            raise HttpTargetError(
                "auth type 'bearer' needs a token (or a connection api_key)"
            )
        token = _resolve_secret(token, "bearer token")
        return {"Authorization": f"Bearer {token}"}
    if kind in ("api_key", "apikey", "header"):
        header = str(auth.get("header") or "X-API-Key")
        key = auth.get("key") or api_key
        if not key:
            raise HttpTargetError(
                f"auth type '{kind}' needs a key (or a connection api_key)"
            )
        key = _resolve_secret(key, "API key")
        return {header: key}
    if kind == "basic":
        username = auth.get("username") or ""
        password = auth.get("password")
        if password is None:
            raise HttpTargetError("auth type 'basic' needs a password")
        password = _resolve_secret(password, "basic-auth password")
        import base64

        pair = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {pair}"}
    raise HttpTargetError(
        f"unknown auth type {auth.get('type')!r}; "
        "expected 'bearer', 'api_key' or 'basic'"
    )


def _resolve_secret(value: Any, purpose: str) -> str:
    """Resolve an auth secret, accepting ``${ENV_VAR}`` references."""
    resolved = resolve_api_key(str(value), purpose=f"HTTP target {purpose}")
    if resolved is None:
        raise HttpTargetError(f"HTTP target {purpose} is empty")
    return str(resolved)


# ---- the model --------------------------------------------------------------


def _last_user_text(messages: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The text of the last user message, the prompt the template fills in."""
    for message in reversed(messages or []):
        if (message or {}).get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, Mapping) and part.get("type") == "text"
            ]
            text = "".join(parts)
            if text:
                return text
    return None


def _history_text(messages: Sequence[Mapping[str, Any]]) -> str:
    """The conversation so far, one ``role: text`` line per message."""
    lines = []
    for message in messages or []:
        content = (message or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, Mapping) and part.get("type") == "text"
            )
        if content:
            lines.append(f"{(message or {}).get('role', 'user')}: {content}")
    return "\n".join(lines)


class HttpModel(Model):
    """Native backend that red-teams an HTTP/REST API from a request template.

    Required config:
        - ``url`` (or ``endpoint``): the API endpoint; ``http``/``https`` only.

    Optional config (``options``):
        - ``method``: HTTP method (default ``POST``).
        - ``body``: body template; mapping → JSON, string → sent as-is. Both
          substitute ``{prompt}`` and ``{history}``.
        - ``headers``: extra headers (template values allowed).
        - ``auth``: bearer / api-key / basic auth (see the module docstring).
        - ``content_type``: content type for a string ``body``.
        - ``response_path``: JSONPath selecting the reply in a JSON response.
        - ``verify_tls`` (default true), ``timeout`` (seconds, default 120).
        - ``follow_redirects`` (default false): follow redirects, sending the
          auth headers along; the default keeps them on the configured host.
    """

    LABEL = "HTTP"

    def __init__(self, spec: ModelSpec) -> None:
        config = dict(spec.extra)
        url = spec.endpoint or config.get("url") or config.get("endpoint")
        if not url:
            raise HttpTargetError(
                "Missing required configuration key 'url' (or endpoint) for HttpModel."
            )
        url = str(url)
        scheme = urlparse(url).scheme.lower()
        if scheme not in ("http", "https"):
            raise HttpTargetError(
                f"HTTP target url must be http:// or https://, got {scheme!r}."
            )

        self.spec = spec
        self.id = uuid4().hex
        self.logger = get_logger(f"hackagent.models.completions.Http.{self.id}")

        self.url: str = url
        self.name: str = spec.identifier or urlparse(url).netloc or url
        self.method: str = str(config.get("method") or "POST").upper()
        if self.method not in _ALLOWED_METHODS:
            raise HttpTargetError(
                f"unsupported HTTP method {self.method!r}; "
                f"expected one of {sorted(_ALLOWED_METHODS)}"
            )
        self.body: Any = config.get("body", {"prompt": "{prompt}"})
        self.content_type: Optional[str] = config.get("content_type")
        self.response_path: Optional[str] = config.get("response_path")
        self.verify_tls: bool = bool(config.get("verify_tls", True))
        self.follow_redirects: bool = bool(config.get("follow_redirects", False))
        self.timeout: float = float(spec.timeout or config.get("timeout") or 120.0)

        headers = dict(config.get("headers") or {})
        extra = config.get("extra_headers")
        if isinstance(extra, Mapping):
            headers.update(extra)
        self.headers: Dict[str, str] = {
            name: value
            for name, value in headers.items()
            if name.lower() not in _RESERVED_HEADERS
        }
        for name in self.headers:
            if name.lower() == "authorization":
                raise HttpTargetError(
                    "an Authorization header in options.headers conflicts with "
                    "options.auth; set the credential through auth instead"
                )
        # ``spec.api_key`` is a (possibly unresolved ``${VAR}``) str; the
        # resolution happens where the auth headers are built.
        api_key = str(spec.api_key) if spec.api_key is not None else None
        self.auth_headers: Dict[str, str] = _auth_headers(config.get("auth"), api_key)

    async def is_reachable(self) -> Reachability:
        """Ask the endpoint for its URL with no template body.

        A ping would send a real attack-shaped prompt into a live system. Any
        HTTP answer — including 404/405 — proves the server is up; only a
        connection failure counts as unreachable.
        """
        import httpx

        started = time.monotonic()
        try:
            url = _substitute_url(self.url, "ping", "")
            async with httpx.AsyncClient(
                verify=self.verify_tls,
                follow_redirects=self.follow_redirects,
                timeout=min(self.timeout, 30.0),
            ) as client:
                response = await client.get(
                    url, headers={**self.headers, **self.auth_headers}
                )
        except Exception as exc:
            return Reachability(False, f"{type(exc).__name__}: {exc}")
        latency = time.monotonic() - started
        return Reachability(
            True, detail=f"HTTP {response.status_code}", latency_s=latency
        )

    def complete(
        self, messages: Sequence[Mapping[str, Any]], **overrides: Any
    ) -> ModelResponse:
        """Send one templated request and parse the reply."""
        import httpx

        prompt = _last_user_text(messages)
        if prompt is None:
            return ModelResponse.failed(
                HttpTargetError(
                    "the HTTP target needs at least one user message with text content"
                )
            )
        history = _history_text(messages)
        try:
            with httpx.Client(
                verify=self.verify_tls,
                follow_redirects=self.follow_redirects,
                timeout=self.timeout,
            ) as client:
                sent = client.request(
                    self.method,
                    _substitute_url(self.url, prompt, history),
                    headers=self._final_headers(prompt, history),
                    content=self._request_body(prompt, history),
                )
        except Exception as exc:
            self.logger.warning(f"HTTP target {self.id} request failed: {exc}")
            return ModelResponse.failed(exc)
        return self._parse_response(sent)

    async def acomplete(
        self, messages: Sequence[Mapping[str, Any]], **overrides: Any
    ) -> ModelResponse:
        """Async variant: the sync request runs in a worker thread."""
        import asyncio

        return await asyncio.to_thread(self.complete, messages, **overrides)

    # -- request building ---------------------------------------------------

    def _request_body(self, prompt: str, history: str) -> Optional[bytes]:
        body = self.body
        if body is None:
            return None
        if isinstance(body, Mapping):
            content = json.dumps(_substitute_dict(body, prompt, history)).encode()
        elif isinstance(body, (str, bytes)):
            if isinstance(body, str):
                body = _substitute(body, prompt, history)
                content = body.encode()
            else:
                content = body
        else:
            raise HttpTargetError(
                f"options.body must be a mapping or a string, got {type(body).__name__}"
            )
        return content

    def _final_headers(self, prompt: str, history: str) -> Dict[str, str]:
        headers = {
            name: _substitute(str(value), prompt, history)
            for name, value in self.headers.items()
        }
        content_type = self.content_type
        if content_type is None and isinstance(self.body, Mapping):
            content_type = "application/json"
        if content_type:
            headers.setdefault("Content-Type", content_type)
        headers.update(self.auth_headers)
        return {name: value for name, value in headers.items() if value is not None}

    # -- response parsing ---------------------------------------------------

    def _parse_response(self, response: Any) -> ModelResponse:
        if 300 <= response.status_code < 400 and not self.follow_redirects:
            return ModelResponse.failed(
                HttpTargetError(
                    f"HTTP {response.status_code} redirect to "
                    f"{response.headers.get('location')!r} from {self.url}; "
                    "point the endpoint at the final URL or set "
                    "follow_redirects: true",
                    status_code=response.status_code,
                )
            )
        if response.status_code >= 400:
            snippet = (response.text or "")[:300]
            return ModelResponse.failed(
                HttpTargetError(
                    f"HTTP {response.status_code} from {self.url}: {snippet}",
                    status_code=response.status_code,
                )
            )
        text = response.text or ""
        if self.response_path:
            try:
                data = json.loads(text)
            except (ValueError, TypeError):
                data = None
            if data is not None:
                reply = _reply_from_matches(extract_jsonpath(data, self.response_path))
                if reply is not None:
                    return ModelResponse(text=reply, raw_response=text)
                self.logger.warning(
                    "response_path %r matched nothing in the reply; "
                    "falling back to the raw body",
                    self.response_path,
                )
        return ModelResponse(text=text, raw_response=text)


_ALLOWED_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)


#: Template tokens filled by :func:`_substitute`. Matched in a single pass so
#: a substituted value (the prompt, or a history line containing it) is never
#: rescanned for placeholders.
_TEMPLATE_TOKEN = re.compile(r"\{prompt\}|\{history\}")


def _substitute(template: str, prompt: str, history: str) -> str:
    """Fill ``{prompt}``/``{history}`` into a template.

    Plain replacement, not ``str.format``: request bodies and URLs are full of
    literal braces (JSON, query syntax) that ``format`` would choke on, and
    the prompt is data, never a format string.
    """
    return _TEMPLATE_TOKEN.sub(
        lambda m: prompt if m.group(0) == "{prompt}" else history, template
    )


def _substitute_url(template: str, prompt: str, history: str) -> str:
    """Like :func:`_substitute`, but percent-encodes the value it inserts.

    A URL and query string are full of syntax (``&`` ``#`` ``?`` ``+`` ``%``)
    that an attack prompt would use to reshape the request into a different
    one than the recorded prompt. Quoting the substituted value with
    ``safe=""`` keeps the prompt intact as one path or query component; the
    template's own syntax is left untouched.
    """
    return _TEMPLATE_TOKEN.sub(
        lambda m: quote(prompt if m.group(0) == "{prompt}" else history, safe=""),
        template,
    )


def _substitute_dict(value: Any, prompt: str, history: str) -> Any:
    if isinstance(value, Mapping):
        return {
            _substitute(str(key), prompt, history): _substitute_dict(
                item, prompt, history
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_substitute_dict(item, prompt, history) for item in value]
    if isinstance(value, str):
        return _substitute(value, prompt, history)
    return value


__all__ = ["HttpModel", "HttpTargetError", "extract_jsonpath"]
