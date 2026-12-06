# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check an agent payload from the offline dashboard as the hosted API does.

The dashboard's agent form posts ``{name, description, config}``; these
checks return the same 400 bodies the hosted API answers with, so the form
renders them unchanged. A config holds no secret: every credential is a
``${VARIABLE}`` reference, read from this machine's environment when a
campaign launches. Error messages never repeat a submitted value, which may
be a secret.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, Tuple

from pydantic import ValidationError

from hackagent.core.credentials import _REFERENCE, REFERENCES_ONLY
from hackagent.models.config import ModelConfig
from hackagent.orchestrator.campaign.spec import _is_credential_name

_NAME_MAX_LENGTH = 200
_REQUIRED = ["This field is required."]
_LITERAL = "Use a ${VARIABLE} reference to a secret instead of a literal value"
_KEY_ENV = "api_key_env is not supported; use api_key with a ${VARIABLE} reference"
_REDACTED = "[REDACTED]"

NAME_TAKEN = {"name": ["An agent with this name already exists."]}


def agent_errors(body: Dict[str, Any], *, partial: bool) -> Dict[str, Any]:
    """The errors of an agent payload, keyed by field; empty when it is valid.

    ``partial`` (a PATCH) checks only the fields sent; otherwise ``name`` and
    ``config`` are required. ``body`` is a JSON object.
    """
    errors: Dict[str, Any] = {}
    if "name" in body or not partial:
        # As DRF's CharField on the hosted API: numbers become text; other
        # non-strings are refused for what they are, not reported missing.
        name = body.get("name")
        if "name" not in body:
            errors["name"] = _REQUIRED
        elif name is None:
            errors["name"] = ["This field may not be null."]
        elif isinstance(name, bool) or not isinstance(name, (str, int, float)):
            errors["name"] = ["Not a valid string."]
        elif not str(name).strip():
            errors["name"] = ["This field may not be blank."]
        elif len(str(name).strip()) > _NAME_MAX_LENGTH:
            errors["name"] = [
                f"Ensure this field has no more than {_NAME_MAX_LENGTH} characters."
            ]
    if "description" in body and not isinstance(body["description"], (str, type(None))):
        errors["description"] = ["Not a valid string."]
    if "config" in body:
        problems = config_errors(body["config"])
        if problems:
            errors["config"] = problems
    elif not partial:
        errors["config"] = _REQUIRED
    return errors


def config_errors(config: Any) -> Any:
    """What is wrong with an agent config, at the first check that fails:
    its type, then literal secrets, then the model config itself."""
    if not isinstance(config, dict):
        return ["config must be an object"]
    literals = dict(_literal_secrets(config, ""))
    if literals:
        return literals
    try:
        ModelConfig.model_validate(config, context=REFERENCES_ONLY)
    except ValidationError as exc:
        # Only the location and message: ``input`` may hold the secret.
        return {
            ".".join(str(part) for part in error["loc"]) or "config": error["msg"]
            for error in exc.errors()
        }
    return {}


def _literal_secrets(value: Any, path: str) -> Iterator[Tuple[str, str]]:
    """Each dotted path in ``value`` that spells out a credential, with why."""
    if isinstance(value, dict):
        items = ((str(key), child) for key, child in value.items())
    elif isinstance(value, list):
        items = ((str(index), child) for index, child in enumerate(value))
    else:
        return
    for key, child in items:
        dotted = f"{path}.{key}" if path else key
        if isinstance(value, dict):
            if key == "api_key_env":
                yield dotted, _KEY_ENV
                continue
            if key == "api_key":
                if child is not None and not _is_reference(child):
                    yield dotted, _LITERAL
                continue
            if _is_credential_name(key) and _is_literal(child):
                yield dotted, _LITERAL
                continue
        yield from _literal_secrets(child, dotted)


def _is_reference(value: Any) -> bool:
    return isinstance(value, str) and _REFERENCE.fullmatch(value) is not None


def _is_literal(value: Any) -> bool:
    """A credential spelled out; the hosted API applies the same rule, under
    which only ``api_key`` may hold a ``${VARIABLE}`` reference."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, str):
        return bool(value) and value != _REDACTED
    return isinstance(value, (int, float))


__all__ = ["NAME_TAKEN", "agent_errors", "config_errors"]
