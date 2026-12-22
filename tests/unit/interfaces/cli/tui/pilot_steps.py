# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Waiting for the TUI the way a slow runner needs.

One ``pilot.pause()`` decides the app is idle by watching the process clock,
which on Windows moves in 15 ms steps, so it can return before a screen has
drawn or a message has landed. These wait for what the test is about to read.
"""

from __future__ import annotations

from typing import Any, Callable

from textual.css.query import NoMatches
from textual.widgets import Select, Static, Tree

from hackagent.interfaces.tui.views.campaign.form import FieldRow
from hackagent.interfaces.tui.views.campaign.welcome import STARTS, WelcomeScreen


async def until(pilot: Any, done: Callable[[], Any], tries: int = 100) -> None:
    """Pause until ``done()`` holds, or ``tries`` pauses have passed.

    The assertion after this says what was missing.
    """
    for _ in range(tries):
        await pilot.pause()
        if done():
            return


def panel_ready(builder: Any) -> bool:
    """Whether the form holds the whole panel of the part the builder shows.

    The builder records the part before it swaps the panel, so for a moment
    the form still holds the last part's boxes and rows. This holds once the
    panel's title is the part's, and every box and row in it has composed
    its own children.
    """
    node = builder._node
    if node is None:
        return False
    form = builder.query_one("#form")
    titles = form.query(".panel-title")
    if len(titles) != 1:
        return False
    if str(titles.first().render()) != builder._panel_title(node):
        return False
    boxes_composed = all(box.query(".box-title") for box in form.query(".box"))
    rows_composed = all(_row_value_composed(row) for row in form.query(FieldRow))
    return boxes_composed and rows_composed


def _row_value_composed(row: Any) -> bool:
    """Whether a row's value widget is ready to be written to.

    A ``Select`` composes in stages: its ``SelectCurrent`` mounts first, and
    its ``#label`` follows on the next pending compose message. Assigning
    ``value`` in that window reaches ``SelectCurrent.update()``, which raises
    ``NoMatches`` on ``#label`` (issue #894, on slow macOS runners). The
    label's presence says the whole select has composed.
    """
    value = row.query(".value")
    if not value:
        return False
    widget = row.query_one(".value")
    if isinstance(widget, Select):
        try:
            widget.query_one("#label", Static)
        except NoMatches:
            return False
    return True


async def walk_to(pilot: Any, builder: Any, root: tuple, presses: int = 40) -> bool:
    """Press down through the builder's outline until it shows the part at
    ``root``; whether it got there.

    After each press it waits for the outline's cursor to move and for the
    builder to show the part under it, panel and all. Pressing again before
    then reads the part the cursor has already left, and walks past the one
    wanted; reading the panel before then reads the last part's.
    """
    tree = builder.query_one(Tree)

    def settled() -> bool:
        if builder._node is None:
            return False
        under = tree.cursor_node
        if under is not None and under.data is not None:
            if builder._node != under.data:
                return False
        return panel_ready(builder)

    for _ in range(presses):
        await until(pilot, settled)
        if settled() and builder._node.root == root:
            return True
        line = tree.cursor_line
        await pilot.press("down")
        await until(pilot, lambda: tree.cursor_line != line)
    await until(pilot, settled)
    return settled() and builder._node.root == root


async def open_a_new_campaign(pilot: Any, app: Any, tries: int = 100) -> None:
    """From the welcome screen: select Campaign, then select New.

    Pressing both Enters blind races on a slow (Windows) runner: if the
    second one lands before the first one's ``OptionSelected`` has been
    handled, the menu still highlights Campaign, so the second Enter
    selects Campaign again and the welcome screen never swaps to its own
    menu. This waits for the swap (the menu shows the campaign entries)
    before pressing the second Enter; if the swap never comes, the wait
    simply passes and the test's own assertion says what was missing.
    """
    await pilot.press("enter")

    def swapped() -> bool:
        screen = app.screen
        return isinstance(screen, WelcomeScreen) and (
            getattr(screen, "_entries", None) is STARTS
        )

    for _ in range(tries):
        await pilot.pause()
        if swapped():
            break
    await pilot.press("enter")


__all__ = ["open_a_new_campaign", "panel_ready", "until", "walk_to"]
