---
sidebar_label: local_api
title: hackagent.interfaces.web._local_api
---

Offline REST surface: the HackAgent API contract served from local SQLite.

With the local backend selected, this blueprint answers dashboard requests
from the SQLite store through the facade. Local is the default backend.

`DELETE /run/<id>` deletes a local run. The campaign run report routes
(`/run/summary`, `/run/<id>/report`, ...) come from :mod:`._run_reports`.
Campaigns are saved to the local
store and launched on this machine: a launch runs the campaign in this process
(see :mod:`._launcher`), and its parent run and attack runs are served like any
other while their results land. Agents are created, edited and deleted here
too, checked as the hosted API checks them (see :mod:`._agent_payload`): their
credentials are `${VARIABLE}` references, read from this machine&#x27;s
environment when a campaign launches. Deleting an agent deletes what was
recorded against it. The other write routes (attacks, runs, results, keys, the
account) return 501. The technique catalogue and campaign schema need no
account either.

#### ACTIVE\_AGENT\_RUN

Why an agent cannot be deleted while one of its runs is going.

#### create\_local\_api

```python
def create_local_api(client) -> Blueprint
```

Build the offline REST blueprint backed by a facade `client`.

