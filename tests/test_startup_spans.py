"""Seam: `startup._Spans.live` (#210), which adds up each span's loaded characters in one sweep
instead of rescanning every part per span. It must give what the definition gives: a part counts
in a span when it was loaded at or before the span's start and stopped counting after it."""
import random

from claude_cost.startup import ZONES, _Spans


def _parts(rng: random.Random) -> list[dict]:
    parts = []
    for _ in range(rng.randint(1, 12)):
        ts = float(rng.randint(0, 8))  # few distinct times, so parts share marks and overlap
        end = rng.choice([float("inf"), ts + rng.randint(1, 5)])
        parts.append({"zone": rng.choice(ZONES), "ts_epoch": ts, "end": end, "chars": rng.randint(1, 900)})
    return parts


def test_each_span_holds_the_characters_of_the_parts_loaded_in_it():
    rng = random.Random(210)
    for _ in range(500):
        parts = _parts(rng)
        spans = _Spans(parts, [])
        for zone in ZONES:
            mine = [p for p in parts if rng.random() < 0.5]  # the Drain sums a subset of the parts
            expected = [sum(p["chars"] for p in mine if p["zone"] == zone and p["ts_epoch"] <= m < p["end"])
                        for m in spans.marks]
            assert spans.live(mine, zone) == expected
