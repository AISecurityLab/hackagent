# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""BackgroundHandler writes another handler's records from a thread of its own."""

from __future__ import annotations

import logging
import threading
import time

import pytest

from hackagent.core.logging import (
    PACKAGE_LOGGER,
    BackgroundHandler,
    PlainFormatter,
    about,
    run_log,
    subject_of,
)


@pytest.fixture(autouse=True)
def logging_on(monkeypatch):
    """The test session silences logging; these tests need it, with the
    package logger open as the CLI opens it."""
    monkeypatch.setattr(logging.getLogger(PACKAGE_LOGGER), "level", logging.DEBUG)
    disabled = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    yield
    logging.disable(disabled)


class Recording(logging.Handler):
    """Keeps what it is handed, and the thread that wrote it."""

    def __init__(self, delay: float = 0.0) -> None:
        super().__init__()
        self.delay = delay
        self.lines: list[str] = []
        self.subjects: list[dict] = []
        self.threads: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        time.sleep(self.delay)
        self.lines.append(record.getMessage())
        self.subjects.append(dict(subject_of(record)))
        self.threads.add(threading.current_thread().name)


def _logger(handler: logging.Handler) -> logging.Logger:
    logger = logging.getLogger(f"test.background.{id(handler)}")
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger


def test_writes_every_record_in_order_off_the_logging_thread():
    target = Recording()
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    for n in range(200):
        logger.info("line %d", n)
    handler.flush()
    assert target.lines == [f"line {n}" for n in range(200)]
    assert target.threads == {"hackagent-log-writer"}
    handler.close()


def test_a_slow_write_does_not_hold_up_the_logging_thread():
    target = Recording(delay=0.05)
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    started = time.perf_counter()
    for n in range(10):
        logger.info("line %d", n)
    logged = time.perf_counter() - started
    handler.close()
    # Ten writes take half a second; logging them took a fraction of it.
    assert logged < 0.1
    assert len(target.lines) == 10


def test_the_message_is_what_it_was_when_logged():
    target = Recording(delay=0.05)
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    items = ["first"]
    logger.info("items: %s", items)
    items.append("changed afterwards")
    handler.close()
    assert target.lines == ["items: ['first']"]


def test_a_line_keeps_what_it_is_about():
    target = Recording()
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    with about(attack="tap", goal=3):
        logger.info("inside")
    logger.info("outside")
    handler.close()
    assert target.subjects == [{"attack": "tap", "goal": 3}, {}]


def test_close_writes_what_is_queued():
    target = Recording(delay=0.01)
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    for n in range(20):
        logger.info("line %d", n)
    handler.close()
    assert len(target.lines) == 20


def test_the_formatter_is_the_targets():
    target = Recording()
    handler = BackgroundHandler(target)
    formatter = PlainFormatter()
    handler.setFormatter(formatter)
    assert target.formatter is formatter
    handler.close()


def test_run_log_has_every_line_once_the_block_ends(tmp_path):
    path = tmp_path / "run.log"
    logger = logging.getLogger("hackagent.test_background_run_log")
    with run_log(path):
        for n in range(50):
            logger.info("step %d", n)
    lines = path.read_text().splitlines()
    assert [line.split("INFO", 1)[1].strip() for line in lines] == [
        f"step {n}" for n in range(50)
    ]


def test_a_record_the_target_fails_on_does_not_stop_the_writer(monkeypatch):
    """A handler that raises once must not leave later records (and flush)
    waiting forever on a writer thread that died."""

    class Flaky(Recording):
        def handle(self, record):
            if record.getMessage() == "boom":
                raise RuntimeError("handler failed")
            return super().handle(record)

    reported = []
    target = Flaky()
    handler = BackgroundHandler(target)
    monkeypatch.setattr(handler, "handleError", lambda record: reported.append(record))
    logger = _logger(handler)
    try:
        logger.warning("boom")
        logger.warning("after")
        done = threading.Event()
        threading.Thread(
            target=lambda: (handler.flush(), done.set()), daemon=True
        ).start()
        assert done.wait(5), "flush() hung after a failing record"
    finally:
        handler.close()
    assert [r.getMessage() for r in reported] == ["boom"]
    assert "after" in target.lines


def _returns(call, timeout: float = 5.0) -> bool:
    """Whether ``call()`` returns within ``timeout`` seconds."""
    done = threading.Event()
    threading.Thread(target=lambda: (call(), done.set()), daemon=True).start()
    return done.wait(timeout)


def test_a_record_queued_while_closing_is_not_left_behind_the_stop():
    """A record counted after close() has flushed, but queued only once
    close() has queued the writer's stop, must not be left behind it:
    flush() would wait for it forever."""
    counted = threading.Event()
    stopping = threading.Event()
    closing = threading.Event()
    racing: list[threading.Thread] = []

    class Held:
        """The handler's queue, holding the racing record back until close()
        queues the writer's stop (or a moment passes, when close() cannot
        get there first)."""

        def __init__(self, inner):
            self.inner = inner

        def put(self, item):
            if getattr(item, "msg", None) == "racing":
                counted.set()
                stopping.wait(0.5)
            elif not isinstance(item, logging.LogRecord):
                stopping.set()
            self.inner.put(item)

        def get(self):
            return self.inner.get()

    class Racing(Recording):
        """Logs from another thread while close() is between its flush and
        stopping the writer."""

        def flush(self):
            if closing.is_set() and not racing:
                racing.append(threading.Thread(target=lambda: logger.info("racing")))
                racing[0].start()
                counted.wait(5)

    target = Racing()
    handler = BackgroundHandler(target)
    handler._queue = Held(handler._queue)
    logger = _logger(handler)
    logger.info("starts the writer")
    handler.flush()
    closing.set()
    handler.close()
    racing[0].join()

    assert _returns(handler.flush), "flush() hung on a record queued after close"
    assert handler._pending == 0


def test_close_while_threads_log_leaves_nothing_pending():
    before = set(threading.enumerate())
    for _ in range(20):
        target = Recording()
        handler = BackgroundHandler(target)
        logger = _logger(handler)
        go = threading.Event()

        def log_lines():
            go.wait()
            for n in range(200):
                logger.info("line %d", n)

        threads = [threading.Thread(target=log_lines) for _ in range(4)]
        for thread in threads:
            thread.start()
        go.set()
        time.sleep(0.001)
        handler.close()
        for thread in threads:
            thread.join()

        assert _returns(handler.flush), "flush() hung after close"
        assert handler._pending == 0
        assert not any(
            t.name == "hackagent-log-writer"
            for t in set(threading.enumerate()) - before
        )


def test_a_record_logged_after_close_is_dropped():
    """The target is closed: a record logged afterwards neither reaches it
    (a closed stream raises, a closed file would be opened again) nor starts
    another writer."""

    class Closed(Recording):
        def emit(self, record):
            if self.closed:
                raise ValueError("I/O operation on closed file.")
            super().emit(record)

        def close(self):
            self.closed = True
            super().close()

    target = Closed()
    target.closed = False
    handler = BackgroundHandler(target)
    logger = _logger(handler)
    logger.info("before")
    handler.close()
    errors = []
    handler.handleError = errors.append
    target.handleError = errors.append
    logger.info("after")

    assert _returns(handler.flush)
    assert target.lines == ["before"]
    assert errors == []
    assert handler._writer is None
