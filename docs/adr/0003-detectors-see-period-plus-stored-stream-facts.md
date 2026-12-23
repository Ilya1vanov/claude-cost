# Detectors see only Period Requests plus Stream facts stored at ingest

Findings run on every dashboard Period tab, and loading every Request in history made that cost grow with total history. Some detectors do need earlier history: Cold resume needs each Request's idle gap and the lifetime median first-request context, and Wide subagent needs each Subagent's first-request context. That history is per Stream: a Stream idle for weeks, or a Subagent whose first Request predates the Period, can sit arbitrarily far back. So the findings load selects only Period Requests. Facts a detector needs from before the Period are computed per Stream at ingest, on the same "inputs changed" trigger as cache classification, and are read back with each Request. Detectors get no all-history rows, so one cannot quietly depend on full history.

The figures learned over all history are not rows a detector sees. The median first-request context is cheap and stays at ingest. The Compact analysis and the Bare subagent context are learned by the first read that needs one and kept as Computed results (ADR-0019) until the data changes, for all Data roots and for a selection alike; so is a selection's own median (#286). Ingest and `root remove` finish sooner, and the first read after a change pays for them, which is accepted. A read saves nothing while an ingest holds the lock, so it neither fails nor waits.

## Considered Options

- **A look-back time window declared by each detector** (the original proposal in #33): any fixed window either misses a long-idle Stream's previous Request, which changes figures, or has to be unbounded.
- **Per-Stream lookups at query time** (the last timestamp before the Period, each Subagent's first Request): this keeps the store unchanged but adds queries on every page load, while ingest already walks every Stream in order.

## Consequences

A new detector that needs history from before the Period must add a stored Stream fact and recompute it at ingest, not read more rows. Lifetime baselines, such as the median first-request context, stay lifetime and do not follow the Period. The Unused startup item Drain is the one exception (#272): it reads which items were used over at least the 30 days up to the Period's end, from the stored tool calls, typed commands, skill attribution and Subagent starts. It still sees no Request rows from before the Period, and the window is bounded, so its cost does not grow with total history.
