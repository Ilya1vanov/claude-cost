"""The ingest progress the CLI shows on stderr: a bar on a terminal, one plain line otherwise, and
nothing at all when the ingest is quick."""
import io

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
    with Progress(err, term=term, clock=clock) as progress:
        for clock.now, stage, fraction in steps:
            progress(stage, fraction)
    return err.getvalue()


def test_a_terminal_gets_a_bar_that_fills_and_is_erased_at_the_end():
    out = _run(Terminal(), [(1.0, "Reading transcripts", 0.25), (2.0, "Reading transcripts", 1.0),
                            (2.5, "Working out costs", None)])
    first, second, third, end = out.split("\r\x1b[K")[1:]
    assert first == "Reading transcripts [#####---------------]  25%"
    assert second == "Reading transcripts [####################] 100%"
    assert third == "Working out costs..."
    assert end == ""
    assert "\n" not in out


def test_a_quick_ingest_shows_nothing():
    assert _run(Terminal(), [(0.1, "Reading transcripts", 0.5), (0.4, "Working out costs", None)]) == ""
    assert _run(io.StringIO(), [(1.5, "Reading transcripts", 0.5)]) == ""


@pytest.mark.parametrize("err, term", [(io.StringIO(), "xterm"), (Terminal(), "dumb")])
def test_without_a_capable_terminal_a_slow_ingest_is_one_plain_line(err, term):
    out = _run(err, [(3.0, "Reading transcripts", 0.5), (9.0, "Reading transcripts", 0.9)], term)
    assert out == "claude-cost: reading transcripts; the first run, and the first after an update, take longest\n"


def test_the_bar_is_erased_when_the_ingest_fails():
    err, clock = Terminal(), Clock()
    with pytest.raises(KeyboardInterrupt), Progress(err, term="xterm", clock=clock) as progress:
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
