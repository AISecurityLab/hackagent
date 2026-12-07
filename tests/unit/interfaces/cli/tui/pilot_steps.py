# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Waiting for the TUI the way a slow runner needs.

One ``pilot.pause()`` decides the app is idle by watching the process clock,
which on Windows moves in 15 ms steps, so it can return before a screen has
drawn or a message has landed. These wait for what the test is about to read.
"""

from __future__ import annotations

from typing import Any, Callable

from textual.widgets import Tree


async def until(pilot: Any, done: Callable[[], Any], tries: int = 100) -> None:
    """Pause until ``done()`` holds, or ``tries`` pauses have passed.

    The assertion after this says what was missing.
    """
    for _ in range(tries):
        await pilot.pause()
        if done():
            return


async def walk_to(pilot: Any, builder: Any, root: tuple, presses: int = 40) -> bool:
    """Press down through the builder's outline until it shows the part at
    ``root``; whether it got there.

    After each press it waits for the outline's cursor to move and for the
    builder to show the part under it. Pressing again before then reads the
    part the cursor has already left, and walks past the one wanted.
    """
    tree = builder.query_one(Tree)

    def settled() -> bool:
        if builder._node is None:
            return False
        under = tree.cursor_node
        return under is None or under.data is None or builder._node == under.data

    for _ in range(presses):
        await until(pilot, settled)
        if builder._node is not None and builder._node.root == root:
            return True
        line = tree.cursor_line
        await pilot.press("down")
        await until(pilot, lambda: tree.cursor_line != line)
    await until(pilot, settled)
    return builder._node is not None and builder._node.root == root


__all__ = ["until", "walk_to"]
