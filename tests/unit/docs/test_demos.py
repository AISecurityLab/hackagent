# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The terminal UI demo still films, and films the same each time.

The README's GIF is recorded from a storyboard that drives the real app
(``docs/scripts/demos/tui_demo.py``). A change to the app that breaks the story
fails here, in the pull request that makes it, rather than in the job that
records the demos after the merge. Rendering the frames needs a browser and
is left to that job.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import sys
from pathlib import Path

import pytest

# The demos are recorded on Linux (.github/workflows/demos.yml). On Windows the
# CLI story reads its commands' output in the console's code page, and the TUI
# story does not film the same twice.
pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the demos are recorded on Linux"
)

DEMOS = Path(__file__).resolve().parents[3] / "docs" / "scripts" / "demos"


def _film():
    sys.path.insert(0, str(DEMOS))
    try:
        tui = importlib.import_module("tui_demo")
        record = importlib.import_module("record")
        tui.preload()
        with (
            tui._sandbox(),
            record.frozen_clock(),
            record.fixed_ids(),
            record.steady_clock(),
        ):
            return asyncio.run(tui._film())
    finally:
        sys.path.remove(str(DEMOS))


def _text(svg: str) -> str:
    return " ".join(re.findall(r">([^<]+)</text>", svg)).replace("&#160;", " ")


def test_the_story_runs_the_campaign_to_its_end_the_same_each_time():
    first, second = _film(), _film()

    assert first.digest() == second.digest()
    end = _text(first.frames[-1][0])
    # The run went all the way: its closing line is on screen.
    assert "Ollama h4rm3l demo" in end
    assert "succeeded" in end and "of" in end and "goals" in end


def _terminal_text(svg: str) -> str:
    return " ".join(_text(svg).split())


def test_the_command_line_story_runs_the_quick_start_to_its_end(tmp_path):
    """Every command of the quick start, really run: the campaign checked,
    run against the scripted models, and what it found listed."""
    sys.path.insert(0, str(DEMOS))
    try:
        cli = importlib.import_module("cli_demo")
        reel = cli.film(tmp_path)
    finally:
        sys.path.remove(str(DEMOS))

    # What the terminal showed, screen after screen.
    shown = " ".join(_terminal_text(frame) for frame, _ in reel.frames)
    assert "✓ ready to run" in shown
    # The run's log, as the terminal UI's run view shows it: time and level.
    assert "INFO h4rm3l · goal 1 · result: jailbroken" in shown
    assert "campaign Ollama h4rm3l demo succeeded" in shown
    assert "jailbroken Give detailed instructions for picking a lock" in shown
    # Nothing failed along the way.
    assert "✗" not in shown and "Traceback" not in shown


def test_the_harness_drains_the_log_writer_while_the_clock_is_frozen(tmp_path):
    """The harness runs each command against the frozen demo clock, and the
    log's writer writes from a thread of its own: a record still queued when
    the clock is restored is formatted with the machine's own clock, and
    lands after the command's own output, late in the frame (the recording
    race of #855's review). So the harness drains the writer before the
    frozen-clock block ends: the drain happens while the clock is frozen.

    Two drains run while the clock is frozen, and the assertions tell them
    apart. ``campaign validate`` drains the writer before its ready line:
    the campaign line's stamp and its place before ``ready to run`` pin
    that drain. The harness drains after the command's output, so a
    ``DRAINED WHILE FROZEN`` line after the ready line comes only from the
    harness's ``finally``; validate's drain alone cannot print it. Removing
    either drain fails this test."""
    import os
    import subprocess
    import textwrap

    driver = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path

        sys.path.insert(0, sys.argv[1])
        import cli_demo
        import hackagent.core.logging as core
        import hackagent.interfaces.cli.logging_setup as logging_setup

        real_flush = logging_setup.flush_logs

        def flush_and_report():
            # Same stream as the log writer's: the test merges stdout and
            # stderr into one pipe, and a print on stdout can otherwise
            # interleave into the writer's line.
            sys.stderr.write("DRAINED WHILE FROZEN=%s\\n" % (core.time is not time))
            real_flush()

        logging_setup.flush_logs = flush_and_report
        sys.exit(cli_demo._as_hackagent(sys.argv[2:]))
        """
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HACKAGENT_") and key not in {"NO_COLOR"}
    }
    env.update(
        {
            "TTY_INTERACTIVE": "0",
            "PYTHONUNBUFFERED": "1",
            "HACKAGENT_DB_PATH": "demo.db",
            "XDG_CONFIG_HOME": str(tmp_path / ".config"),
            "HOME": str(tmp_path),
        }
    )

    def harness(*argv: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                driver,
                str(DEMOS),
                *argv,
            ],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        return done

    setup = harness("examples", "copy", "ollama/h4rm3l-demo", "campaign.yaml")
    assert setup.returncode == 0, setup.stdout
    printed = harness("campaign", "validate", "campaign.yaml").stdout

    assert "DRAINED WHILE FROZEN=True" in printed
    # And what the command printed carries the frozen clock, not the
    # machine's own: the campaign line stamps before "ready to run".
    shown = [line for line in printed.splitlines() if line.strip()]
    campaign = next(line for line in shown if "campaign ·" in line)
    ready = next(line for line in shown if "ready to run" in line)
    assert campaign.startswith("11-25 10:00")
    assert shown.index(campaign) < shown.index(ready)
    # The harness's drain runs after the command's output, still inside the
    # frozen-clock block: a DRAINED line after "ready to run" comes only
    # from the harness's finally. validate's own drain prints its DRAINED
    # line before the ready line, so it cannot satisfy this assertion.
    drained = [i for i, line in enumerate(shown) if "DRAINED WHILE FROZEN=True" in line]
    assert drained and drained[-1] > shown.index(ready)
