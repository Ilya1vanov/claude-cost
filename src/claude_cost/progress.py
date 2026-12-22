"""Ingest progress for the CLI, on stderr: a bar (or a spinner with elapsed seconds, for a step whose
fraction is unknown) on a terminal, one plain line per slow step for a script or an agent. Both wait,
so a quick ingest shows nothing."""
from __future__ import annotations

import os
import threading
import time

BAR_AFTER, LINE_AFTER = 0.5, 2.0  # seconds into a step
REDRAW_EVERY = 0.1  # seconds between spinner redraws
WIDTH = 20
SPINNER = "|/-\\"
_ERASE = "\r\x1b[K"
_FIRST_RUN_LINE = "claude-cost: reading transcripts; the first run, and the first after an update, take longest"


def quiet(stage: str | None, fraction: float | None = None) -> None:
    """The progress callback that shows nothing: the default wherever a step can report."""


class Progress:
    """Called with (stage, fraction done), or None as the fraction where it is not known.

    While a step runs, a background thread calls `tick()` every 0.1s so the spinner and the elapsed
    seconds keep moving during one long call. `redraw=False` starts no thread: a test calls `tick()`."""

    def __init__(self, err, term: str | None = None, clock=time.monotonic, redraw: bool = True):
        self._err, self._clock = err, clock
        self._step_start = clock()
        self._bar = err.isatty() and (os.environ.get("TERM") if term is None else term) != "dumb"
        self._shown = ""
        self._lined: set[str] = set()
        self._stage: str | None = None
        self._fraction: float | None = None
        self._redraw, self._lock = redraw, threading.Lock()
        self._stop, self._thread = threading.Event(), None

    def __call__(self, stage: str | None, fraction: float | None = None) -> None:
        """A stage of None ends the step and erases its bar, so that other lines can follow."""
        with self._lock:
            if stage is None:
                self._erase()
            if stage != self._stage:
                if self._stage is not None:
                    self._step_start = self._clock()
                self._stage = stage
            self._fraction = fraction
            self._draw()

    def tick(self) -> None:
        """Redraw the current step: what the thread does every 0.1s."""
        with self._lock:
            self._draw()

    def _draw(self) -> None:
        if self._stage is None:
            return
        elapsed = self._clock() - self._step_start
        if elapsed < (BAR_AFTER if self._bar else LINE_AFTER):
            return
        stage = self._stage
        if not self._bar:
            if stage not in self._lined:
                self._lined.add(stage)
                self._shown = _FIRST_RUN_LINE if stage == "Reading transcripts" else f"claude-cost: {stage[0].lower()}{stage[1:]}"
                print(self._shown, file=self._err, flush=True)
            return
        if self._fraction is None:
            text = f"{stage} {SPINNER[int(round(elapsed / REDRAW_EVERY, 6)) % len(SPINNER)]} {int(elapsed)}s"
        else:
            done = int(self._fraction * WIDTH)
            text = f"{stage} [{'#' * done}{'-' * (WIDTH - done)}] {int(self._fraction * 100):>3}%"
        if text != self._shown:
            self._shown = text
            self._err.write(_ERASE + text)
            self._err.flush()

    def _run(self) -> None:
        while not self._stop.wait(REDRAW_EVERY):
            self.tick()

    def __enter__(self) -> "Progress":
        if self._redraw:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._thread:
            self._stop.set()
            self._thread.join()
        with self._lock:
            self._erase()

    def _erase(self) -> None:
        if self._bar and self._shown:
            self._err.write(_ERASE)
            self._err.flush()
            self._shown = ""
