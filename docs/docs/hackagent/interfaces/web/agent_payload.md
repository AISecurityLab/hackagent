---
sidebar_label: agent_payload
title: hackagent.interfaces.web._agent_payload
---

Check an agent payload from the offline dashboard as the hosted API does.

The dashboard&#x27;s agent form posts `{name, description, config}`; these
checks return the same 400 bodies the hosted API answers with, so the form
renders them unchanged. A config holds no secret: every credential is a
`${VARIABLE}` reference, read from this machine&#x27;s environment when a
campaign launches. Error messages never repeat a submitted value, which may
be a secret.

#### agent\_errors

```python
def agent_errors(body: Dict[str, Any], *, partial: bool) -> Dict[str, Any]
```

The errors of an agent payload, keyed by field; empty when it is valid.

`partial` (a PATCH) checks only the fields sent; otherwise `name` and
`config` are required. `body` is a JSON object.

#### config\_errors

```python
def config_errors(config: Any) -> Any
```

What is wrong with an agent config, at the first check that fails:
its type, then literal secrets, then the model config itself.

