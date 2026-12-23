"""The ingest progress the CLI shows on stderr: a bar on a terminal, one plain line otherwise, and
nothing at all when the ingest is quick."""
import io
import json
import time

import pytest

from claude_cost import cli, ingest, store
from claude_cost.progress import Progress
from conftest import NOW
from helpers import ingested_main, req


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def _run(err, steps, term="xterm"):
    """Feeds (seconds since the start, stage, fraction) steps to a Progress on `err`."""
    clock = Clock()
    with Progress(err, term=term, clock=clock, redraw=False) as progress:
        for clock.now, stage, fraction in steps:
            progress(stage, fraction)
    return err.getvalue()


def test_a_terminal_gets_a_bar_that_fills_and_is_erased_at_the_end():
    out = _run(Terminal(), [(1.0, "Reading transcripts", 0.25), (2.0, "Reading transcripts", 1.0),
                            (2.5, "Working out costs", None)])
    first, second, end = out.split("\r\x1b[K")[1:]
    assert first == "Reading transcripts [#####---------------]  25%"
    assert second == "Reading transcripts [####################] 100%"
    assert end == ""
    assert "\n" not in out


def test_a_step_without_a_fraction_shows_a_spinner_and_elapsed_seconds_after_half_a_second():
    err, clock = Terminal(), Clock()
    clock.now = 1.0
    with Progress(err, term="xterm", clock=clock, redraw=False) as progress:
        progress("Working out costs", None)
        assert err.getvalue() == ""
        clock.now = 1.6
        progress.tick()
        clock.now = 4.2
        progress.tick()
    assert err.getvalue().split("\r\x1b[K")[1:] == ["Working out costs - 0s", "Working out costs | 3s", ""]


def test_the_spinner_keeps_moving_during_one_long_call():
    err, clock = Terminal(), Clock()
    with Progress(err, term="xterm", clock=clock, redraw=False) as progress:
        progress("Working out costs", None)
        frames = []
        for clock.now in (0.6, 0.7, 0.8, 0.9, 1.0):
            progress.tick()
            frames.append(err.getvalue().split("\r\x1b[K")[-1])
    assert frames == ["Working out costs - 0s", "Working out costs \\ 0s", "Working out costs | 0s",
                      "Working out costs / 0s", "Working out costs - 1s"]


def test_the_background_thread_redraws_without_a_call(monkeypatch):
    monkeypatch.setattr("claude_cost.progress.REDRAW_EVERY", 0.01)
    err, clock = Terminal(), Clock()
    with Progress(err, term="xterm", clock=clock) as progress:
        progress("Working out costs", None)
        clock.now = 5.0
        for _ in range(500):
            if "5s" in err.getvalue():
                break
            time.sleep(0.01)
    assert "Working out costs" in err.getvalue() and "5s" in err.getvalue()


def test_a_slow_step_without_a_terminal_is_one_plain_line_and_a_slow_later_step_is_another():
    err, clock = io.StringIO(), Clock()
    with Progress(err, term="xterm", clock=clock, redraw=False) as progress:
        progress("Reading transcripts", 0.5)
        clock.now = 3.0
        progress("Reading transcripts", 1.0)
        progress("Working out costs", None)
        clock.now = 4.0
        progress.tick()
        assert err.getvalue().count("\n") == 1
        clock.now = 5.5
        progress.tick()
        progress.tick()
    assert err.getvalue().splitlines()[1:] == ["claude-cost: working out costs"]


def test_a_quick_ingest_shows_nothing():
    assert _run(Terminal(), [(0.1, "Reading transcripts", 0.5), (0.4, "Working out costs", None)]) == ""
    assert _run(io.StringIO(), [(1.5, "Reading transcripts", 0.5)]) == ""


@pytest.mark.parametrize("err, term", [(io.StringIO(), "xterm"), (Terminal(), "dumb")])
def test_without_a_capable_terminal_a_slow_ingest_is_one_plain_line(err, term):
    out = _run(err, [(3.0, "Reading transcripts", 0.5), (9.0, "Reading transcripts", 0.9)], term)
    assert out == "claude-cost: reading transcripts; the first run, and the first after an update, take longest\n"


def test_the_bar_is_erased_when_the_ingest_fails():
    err, clock = Terminal(), Clock()
    with pytest.raises(KeyboardInterrupt), Progress(err, term="xterm", clock=clock, redraw=False) as progress:
        clock.now = 1.0
        progress("Reading transcripts", 0.5)
        raise KeyboardInterrupt
    assert err.getvalue().endswith("\r\x1b[K")


def test_an_unchanged_bar_is_not_drawn_again():
    out = _run(Terminal(), [(1.0, "Reading transcripts", 0.500), (1.1, "Reading transcripts", 0.501)])
    assert out.count("50%") == 1


def test_ingest_reports_the_share_of_new_bytes_read(root, tmp_path):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:01:00Z")])
    root.write_transcript("p", "s2", [req("m2", "2026-10-29T10:02:00Z")])
    conn, seen = store.connect(tmp_path / "s.sqlite"), []
    ingest.ingest(conn, [root.path], progress=lambda *a: seen.append(a))
    read = [f for stage, f in seen if f is not None]
    assert len(read) == 2 and read == sorted(read) and 0 < read[0] < 1 and read[-1] == 1
    assert seen[-1][1] is None  # what follows the reading has no known share
    seen.clear()
    ingest.ingest(conn, [root.path], progress=lambda *a: seen.append(a))
    assert [f for _, f in seen if f is not None] == []  # nothing new to read


def test_a_command_keeps_stdout_clean_and_a_quick_ingest_silent_on_a_terminal(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:01:00Z")])
    out, err = io.StringIO(), Terminal()
    assert ingested_main(["today"], env=configure(root), now=NOW, out=out, err=err) == 0
    assert out.getvalue().startswith("Today") and "Reading" not in err.getvalue()


class Ticking:
    """A clock that moves three seconds on every reading, so a command's progress sees a slow run."""
    now = 0.0

    def __call__(self):
        self.now += 3.0
        return self.now


def test_a_slow_ingest_through_the_cli_prints_its_steps_on_stderr_only(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:01:00Z")])
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["ingest"], env=configure(root), now=NOW, out=out, err=err, clock=Ticking()) == 0
    assert "claude-cost: working out costs\n" in err.getvalue()
    assert "reading transcripts" in err.getvalue() and "costs" not in out.getvalue()


def test_a_slow_ingest_through_the_cli_is_erased_on_a_terminal(root, configure):
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:01:00Z")])
    out, err = io.StringIO(), Terminal()
    assert cli.main(["ingest"], env=configure(root), now=NOW, out=out, err=err, clock=Ticking()) == 0
    assert "Working out costs" in err.getvalue() and err.getvalue().endswith("\r\x1b[K")
    assert out.getvalue() == "Ingested: 1 requests in the store\n"


def test_ending_a_step_erases_the_bar_so_a_line_can_follow():
    err, clock = Terminal(), Clock()
    with Progress(err, term="xterm", clock=clock, redraw=False) as progress:
        progress("Looking up", None)
        clock.now += 1
        progress.tick()
        progress(None)
        assert err.getvalue().endswith("\r\x1b[K")
        shown = err.getvalue()
        clock.now += 1
        progress.tick()
        assert err.getvalue() == shown


def test_a_slow_compact_analysis_shows_progress_once_on_stderr_only(root, configure):
    env = configure(root)
    root.write_transcript("p", "s1", [req("m1", "2026-10-29T10:01:00Z")])
    assert cli.main(["ingest"], env=env, now=NOW, out=io.StringIO(), err=io.StringIO()) == 0

    def compact():
        out, err = io.StringIO(), io.StringIO()
        assert cli.main(["compact", "--json"], env=env, now=NOW, out=out, err=err, clock=Ticking()) == 0
        return json.loads(out.getvalue()), err.getvalue()
    first, shown = compact()
    assert "claude-cost: learning Compact thresholds\n" in shown
    again, silent = compact()  # read from the store: nothing to wait for
    assert again == first and "learning" not in silent

