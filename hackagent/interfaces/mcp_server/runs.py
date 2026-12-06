# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Campaign runs the MCP server started, each on a thread of its own.

A run can take minutes to hours, longer than a client waits for one tool
call, so ``start_run`` returns as soon as the run is on its way and the
client asks for its status and results as it goes. What a run logs is kept
in a short tail for the status to show.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from hackagent.core.credentials import run_environment
from hackagent.core.logging import PACKAGE_LOGGER, capture, opened
from hackagent.orchestrator.campaign import (
    CampaignCancelled,
    CampaignResult,
    CampaignSpec,
    run_campaign,
    summary,
)
from hackagent.orchestrator.execution import RunEnded

#: How many of a run's latest log lines its status shows.
LOG_TAIL = 40

#: Runs a campaign; :func:`run_campaign`, replaced in tests.
Runner = Callable[..., CampaignResult]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Run:
    """One campaign run and where it is."""

    id: str
    campaign: str
    source: str
    spec: CampaignSpec
    started_at: str = field(default_factory=_now)
    #: ``running``, then ``completed``, ``failed`` or ``cancelled``.
    status: str = "running"
    finished_at: Optional[str] = None
    result: Optional[CampaignResult] = None
    error: Optional[str] = None
    log: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_TAIL))
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None

    def status_report(self) -> dict[str, Any]:
        """Where the run is, and its summary once it has ended."""
        report: dict[str, Any] = {
            "run_id": self.id,
            "campaign": self.campaign,
            "source": self.source,
            "status": self.status,
            "dry_run": self.spec.execution.dry_run,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "output_directory": self.spec.execution.output.directory,
            "log_tail": list(self.log),
        }
        if self.error is not None:
            report["error"] = self.error
        if self.result is not None:
            report["summary"] = summary(self.result)
        return report


class _Tail(logging.Handler):
    """Keeps a run's log lines in its tail."""

    def __init__(self, lines: deque[str]) -> None:
        super().__init__()
        self.lines = lines

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(f"{record.levelname.lower()} {record.getMessage()}")
        except Exception:  # pragma: no cover - a log line is never worth a crash
            self.handleError(record)


class Runs:
    """The runs this server started, by id."""

    def __init__(self, settings: Any = None, runner: Runner = run_campaign) -> None:
        self.settings = settings
        self._runner = runner
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    def start(
        self, spec: CampaignSpec, source: str, environment: dict[str, str]
    ) -> Run:
        """Start ``spec`` on a thread of its own and return its run.

        ``environment`` is what its ``${VARIABLE}`` references read besides
        the process environment (the bound gateway key).
        """
        run = Run(
            id=uuid.uuid4().hex[:12],
            campaign=spec.campaign.name,
            source=source,
            spec=spec,
        )
        run.thread = threading.Thread(
            target=self._work,
            args=(run, environment),
            name=f"hackagent-mcp-run-{run.id}",
            daemon=True,
        )
        with self._lock:
            self._runs[run.id] = run
        run.thread.start()
        return run

    def _work(self, run: Run, environment: dict[str, str]) -> None:
        # Scoped to this thread's context: two runs at once each read their
        # own variables and log to their own tail. The package logger is
        # opened to INFO only if nobody configured logging (the CLI does).
        with (
            opened({PACKAGE_LOGGER: logging.INFO}),
            capture(_Tail(run.log), logging.INFO),
            run_environment(environment),
        ):
            try:
                result = self._runner(
                    run.spec, cancel=run.cancel, settings=self.settings
                )
            except CampaignCancelled:
                run.status = "cancelled"
            except RunEnded as exc:
                # A run the platform tracks, ended there: cancelled from the
                # dashboard, out of credits, or no longer accepted.
                run.status = exc.outcome.status.lower()
                run.result = exc.outcome.result
                run.error = exc.outcome.note or None
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
                run.status = "failed"
            else:
                run.result = result
                run.status = "completed"
            finally:
                run.finished_at = _now()

    def get(self, run_id: str) -> Run:
        """The run ``run_id``; :class:`KeyError` when there is none."""
        with self._lock:
            return self._runs[run_id]

    def all(self) -> list[Run]:
        """Every run, oldest first."""
        with self._lock:
            return list(self._runs.values())

    def cancel(self, run_id: str) -> Run:
        """Ask the run to stop; it records itself as cancelled."""
        run = self.get(run_id)
        run.cancel.set()
        return run

    def shutdown(self, timeout: float = 10.0) -> None:
        """Cancel every running run and wait a while for each to stop."""
        for run in self.all():
            if run.status == "running":
                run.cancel.set()
        for run in self.all():
            if run.thread is not None:
                run.thread.join(timeout)


__all__ = ["LOG_TAIL", "Run", "Runs"]
