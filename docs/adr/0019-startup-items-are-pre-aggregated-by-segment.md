# Startup items are pre-aggregated by segment

The Startup ledger and the Unused startup item Drain priced Startup items from the stored parts on every load. They read every part of every Stream in the Period, worked out which parts each Request carried, and split each Request's cost across them (ADR-0015). That made them the slowest work in the app, and it repeated work whose result never changes after ingest. The Period only picks which Requests get summed.

Ingest now stores that work, for the Streams it changed only, grouped by **segment**: within one Stream, the Startup item text in one zone of the prompt (front or rest) that is loaded and removed at the same moments. Every item in a segment was carried by the same Requests, so pricing happens once per segment rather than once per item. A Stream usually has a handful of segments and hundreds of items. Ingest stores:

- each segment and its items with their characters;
- each Request's cost per character in each zone;
- each segment's summed rate per local day;
- each item's uses per Project and local day.

A Period's figures are then sums over whole days. Two things are worked out per load because they depend on the whole Period: the Prompt tier surcharge, which depends on which items are unused across the Period, and the Project a Stream is charged to, which is the Project of its first Request in the Period. Every figure equals what the per-load computation gave.

## Considered Options

- **Keep pricing on every load and only cache results**: the first load of each Period stays slow, and every ingest with a change clears the cache.
- **One row per Request and item**: simple to sum, but many times larger than the parts it replaces.
- **Join each item's loaded range to the Requests at load time**: exact, but slower than pricing in Python, because the join still pairs every item with every Request that carried it.

## Consequences

- A `timezone` change rebuilds the per-day tables at the next ingest.
- Ingest does the pricing work for changed Streams, so an ingest with changes takes a little longer.
