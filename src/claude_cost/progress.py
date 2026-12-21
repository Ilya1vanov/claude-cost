"""Ingest progress for the CLI, on stderr: a bar on a terminal, one plain line for a script or an
agent. Both wait, so a quick ingest shows nothing."""
from __future__ import annotations

import os
import time

BAR_AFTER, LINE_AFTER = 0.5, 2.0  # seconds
WIDTH = 20
_ERASE = "\r\x1b[K"


class Progress:
    """Called with (stage, fraction done), or None as the fraction where it is not known."""

    def __init__(self, err, term: str | None = None, clock=time.monotonic):
        self._err, self._clock, self._start = err, clock, clock()
        self._bar = err.isatty() and (os.environ.get("TERM") if term is None else term) != "dumb"
        self._shown = ""

    def __call__(self, stage: str, fraction: float | None = None) -> None:
        if self._clock() - self._start < (BAR_AFTER if self._bar else LINE_AFTER):
            return
        if not self._bar:
            if not self._shown:
                self._shown = "claude-cost: reading transcripts; the first run, and the first after an update, take longest"
                print(self._shown, file=self._err, flush=True)
            return
        if fraction is None:
            text = f"{stage}..."
        else:
            done = int(fraction * WIDTH)
            text = f"{stage} [{'#' * done}{'-' * (WIDTH - done)}] {int(fraction * 100):>3}%"
        if text != self._shown:
            self._shown = text
            self._err.write(_ERASE + text)
            self._err.flush()

    def __enter__(self) -> "Progress":
        return self

    def __exit__(self, *exc) -> None:
        if self._bar and self._shown:
            self._err.write(_ERASE)
            self._err.flush()
