# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Turn a captured request — a ``curl`` command or a HAR entry — into the
``options``/``connection`` block of an ``HTTP`` campaign target.

Both parsers are pure functions over text: they never make a request and never
print a secret. A copied ``curl`` or a browser export usually carries live
credentials (``Authorization`` headers, ``-u user:pass``); the parsers move
those into ``options.auth`` and leave them out of ``connection.headers``,
because a campaign file is committed and shared. Replace an extracted value
with a ``${ENV_VAR}`` reference before running.

``Cookie`` and ``X-CSRF-Token`` headers are session credentials, not target
configuration: they are dropped, and their names are reported through the
optional ``warnings`` list so the caller can tell the user. An
``Authorization`` header with a scheme the target runtime does not know
(``Token``, ``ApiKey``, ...) becomes an ``api_key`` auth block that sends the
header value verbatim, so the import never yields a block that cannot run.
"""

from __future__ import annotations

import base64
import binascii
import json
import shlex
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

#: Headers a browser or CLI adds to every request that say nothing about the
#: target; importing them would only add noise to the campaign file.
_SKIP_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "accept-encoding",
        "accept-language",
        "sec-fetch-mode",
        "sec-fetch-site",
        "sec-fetch-dest",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "upgrade-insecure-requests",
        "user-agent",
        "pragma",
        "cache-control",
        "origin",
        "referer",
    }
)

#: Header names whose value looks like a credential, so it goes to
#: ``options.auth`` (as an API key) instead of plain headers.
_CREDENTIAL_HEADERS = ("x-api-key", "api-key", "apikey", "x-auth-token", "auth-token")

#: Session credentials a browser replay carries. They are not target
#: configuration: they expire, they identify one logged-in session, and
#: committing them leaks it. Dropped, and reported through ``warnings``.
_SESSION_HEADERS = frozenset({"cookie", "x-csrf-token"})


class ImportTargetError(ValueError):
    """The captured request cannot describe an HTTP target."""


def _target_block(
    *,
    name: str,
    url: str,
    method: str,
    headers: Dict[str, str],
    body: Optional[Any],
    auth: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """The campaign-target dict both parsers return."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ImportTargetError(
            f"the captured URL must be http:// or https://, got {url!r}"
        )
    connection: Dict[str, Any] = {
        "provider": "http",
        "type": "HTTP",
        "endpoint": url,
    }
    if headers:
        connection["headers"] = headers
    options: Dict[str, Any] = {"method": method}
    if body is not None:
        options["body"] = body
    if auth is not None:
        options["auth"] = auth
    target: Dict[str, Any] = {"name": name, "connection": connection}
    if options:
        target["options"] = options
    return target


def _split_header(header: str) -> Optional[Tuple[str, str]]:
    """``"Name: value"`` → ``(name, value)``, or ``None`` when malformed."""
    name, separator, value = header.partition(":")
    if not separator or not name.strip():
        return None
    return name.strip(), value.strip()


def _classify_header(
    name: str,
    value: str,
    headers: Dict[str, str],
    auth: Dict[str, Any],
    notes: Optional[List[str]] = None,
) -> None:
    """Route one captured header into plain headers or the auth block.

    Session credentials (``Cookie``, ``X-CSRF-Token``) are dropped and
    reported in ``notes``; ``Authorization`` always ends up in ``auth`` —
    bearer/basic decode into their blocks, any other scheme becomes an
    ``api_key`` block that sends the header value verbatim.
    """
    lower = name.lower()
    if lower in _SKIP_HEADERS:
        return
    if lower in _SESSION_HEADERS:
        if notes is not None:
            notes.append(
                f"the captured {name} header is a session credential; it was "
                "dropped, not committed with the target"
            )
        return
    if lower == "authorization":
        scheme, _, credential = value.partition(" ")
        scheme = scheme.lower()
        credential = credential.strip()
        if scheme == "bearer" and credential:
            auth.update({"type": "bearer", "token": credential})
            return
        if scheme == "basic" and credential:
            try:
                pair = base64.b64decode(credential).decode("utf-8")
            except (binascii.Error, ValueError, UnicodeDecodeError):
                pair = None
            if pair is not None:
                username, _, password = pair.partition(":")
                auth.update(
                    {"type": "basic", "username": username, "password": password}
                )
                return
        # Any other scheme (Token, ApiKey, ...), a valueless Bearer/Basic, or
        # an undecodable Basic value is sent back verbatim as an API-key
        # header: an Authorization in plain headers would be rejected by
        # HttpModel, so the import must not leave one there.
        auth.update({"type": "api_key", "header": name, "key": value})
        return
    if lower in _CREDENTIAL_HEADERS and value:
        auth.update({"type": "api_key", "header": name, "key": value})
        return
    headers[name] = value


def parse_curl(
    command: str,
    *,
    name: str = "imported-target",
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Parse a ``curl`` command line into an HTTP campaign target block.

    Understands the flags a chat-API capture uses: ``-X``/``--request``,
    repeated ``-H``/``--header``, ``-d``/``--data``/``--data-raw``/
    ``--data-binary``/``--data-urlencode`` (joined with ``&`` like curl does),
    ``-u``/``--user`` for basic auth, and the URL as a bare argument or after
    ``--url``. Shell quoting follows ``shlex`` rules. Dropped session
    credentials (``Cookie``/``X-CSRF-Token`` headers, ``-b``/``--cookie``)
    are reported in ``warnings`` when a list is given.
    """
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        raise ImportTargetError(f"cannot parse the curl command: {exc}") from exc
    if not tokens or tokens[0] != "curl":
        raise ImportTargetError("the command must start with 'curl'")

    method: Optional[str] = None
    url: Optional[str] = None
    headers: Dict[str, str] = {}
    auth: Dict[str, Any] = {}
    data: List[str] = []
    notes: List[str] = []

    #: Long flags that take their value as the next token (or ``--flag=value``).
    value_flags = {
        "request": "request",
        "header": "header",
        "user": "user",
        "url": "url",
        "data": "data",
        "data-raw": "data",
        "data-binary": "data",
        "data-urlencode": "data",
        "cookie": "cookie",
    }
    #: Short flags whose value may be attached (``-H'x: y'``) or the next token.
    short_value_flags = {
        "X": "request",
        "H": "header",
        "d": "data",
        "u": "user",
        "b": "cookie",
    }

    def add_header(value: str) -> None:
        pair = _split_header(value) if value else None
        if pair:
            _classify_header(pair[0], pair[1], headers, auth, notes)

    def add_user(value: str) -> None:
        username, _, password = (value or "").partition(":")
        auth.update({"type": "basic", "username": username, "password": password})

    def consume(kind: str, value: Optional[str]) -> None:
        if kind == "request":
            nonlocal method
            method = (value or "").upper() or method
        elif kind == "header":
            add_header(value or "")
        elif kind == "user":
            add_user(value or "")
        elif kind == "data":
            data.append(value or "")
        elif kind == "cookie":
            notes.append(
                "the captured cookie is a session credential; it was "
                "dropped, not committed with the target"
            )
        elif kind == "url":
            nonlocal url
            url = value

    index = 1
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            continue
        if token.startswith("--"):
            flag, equals, inline = token.partition("=")
            kind = value_flags.get(flag[2:])
            if kind is None:
                continue  # unknown long flag: ignore it
            if equals or kind == "url":
                # ``--flag=value`` always carries the value inline; ``--url``
                # and unknown-to-us cases read the next token when not inline.
                consume(kind, inline if equals else _next_token(tokens, index))
                index += 0 if equals else 1
            else:
                consume(kind, _next_token(tokens, index))
                index += 1
            continue
        if token.startswith("-") and len(token) > 1:
            flag, attached = token[1:2], token[2:]
            kind = short_value_flags.get(flag)
            if kind is None:
                continue  # unknown short flag: ignore it
            if attached:
                consume(kind, attached)
            else:
                consume(kind, _next_token(tokens, index))
                index += 1
            continue
        if url is None:
            url = token

    if url is None:
        raise ImportTargetError("no URL found in the curl command")
    if method is None:
        method = "POST" if data else "GET"
    body: Optional[Any] = None
    if data:
        joined = "&".join(data)
        body = _maybe_json(joined)
        if body is None:
            body = joined
    if warnings is not None:
        warnings.extend(notes)
    return _target_block(
        name=name,
        url=url,
        method=(method or "GET").upper(),
        headers=headers,
        body=body,
        auth=auth or None,
    )


def _next_token(tokens: List[str], index: int) -> Optional[str]:
    return tokens[index] if index < len(tokens) else None


def _maybe_json(text: str) -> Optional[Any]:
    """Parse a data payload as JSON when it is one, else ``None``."""
    stripped = text.strip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        return None


def parse_har(
    har: Any,
    *,
    name: str = "imported-target",
    method: Optional[str] = "POST",
    index: Optional[int] = None,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Pick one request out of a HAR export and build an HTTP target block.

    ``har`` is a parsed HAR document (or its JSON text). With ``index`` the
    entry at that position is used; otherwise the last entry whose request
    method matches ``method`` (default ``POST``), falling back to the last
    entry. Browser noise headers are dropped, credential headers become
    ``options.auth`` so the secret stays out of committed headers, and
    session credentials (``Cookie``, ``X-CSRF-Token``) are dropped and
    reported in ``warnings`` when a list is given.
    """
    if isinstance(har, (str, bytes)):
        try:
            har = json.loads(har)
        except ValueError as exc:
            raise ImportTargetError(f"the HAR file is not valid JSON: {exc}") from exc
    if not isinstance(har, Mapping):
        raise ImportTargetError("the HAR document must be a JSON object")
    log = har.get("log")
    entries = log.get("entries") if isinstance(log, Mapping) else None
    if not isinstance(entries, list) or not entries:
        raise ImportTargetError("the HAR file has no log entries")
    if index is not None:
        if not 0 <= index < len(entries):
            raise ImportTargetError(
                f"HAR entry index {index} is out of range (0..{len(entries) - 1})"
            )
        entry: Any = entries[index]
    else:
        wanted = (method or "").upper()
        chosen = None
        for candidate in entries:
            request = (
                candidate.get("request") if isinstance(candidate, Mapping) else None
            )
            if (
                isinstance(request, Mapping)
                and str(request.get("method", "")).upper() == wanted
            ):
                chosen = candidate
        entry = chosen or entries[-1]
    request = entry.get("request") if isinstance(entry, Mapping) else None
    if not isinstance(request, Mapping):
        raise ImportTargetError("the chosen HAR entry has no request")
    url = request.get("url")
    if not isinstance(url, str) or not url:
        raise ImportTargetError("the chosen HAR entry has no URL")
    request_method = str(request.get("method") or "GET").upper()
    headers: Dict[str, str] = {}
    auth: Dict[str, Any] = {}
    notes: List[str] = []
    for header in request.get("headers") or []:
        if not isinstance(header, Mapping):
            continue
        header_name = str(header.get("name") or "")
        header_value = str(header.get("value") or "")
        if header_name and header_value:
            _classify_header(header_name, header_value, headers, auth, notes)
    post_raw = request.get("postData")
    post = post_raw if isinstance(post_raw, Mapping) else None
    body: Optional[Any] = None
    if post is not None:
        text = post.get("text")
        if isinstance(text, str) and text:
            body = _maybe_json(text)
            if body is None:
                body = text
    if warnings is not None:
        warnings.extend(notes)
    return _target_block(
        name=name,
        url=url,
        method=request_method,
        headers=headers,
        body=body,
        auth=auth or None,
    )


__all__ = ["ImportTargetError", "parse_curl", "parse_har"]
