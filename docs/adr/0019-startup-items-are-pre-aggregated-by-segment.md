# Startup items are pre-aggregated by segment

The Startup ledger and the Unused startup item Drain priced Startup items from the stored parts on every load. They read every part of every Stream in the Period, worked out which parts each Request carried, and split each Request's cost across them (ADR-0015). That made them the slowest work in the app, and it repeated work whose result never changes after ingest. The Period only picks which Requests get summed.

Ingest now stores that work, for the Streams it changed only, grouped by **segment**: within one Stream, the items in one zone of the prompt (front or rest) that start and stop counting at the same moments (ADR-0015 says when one stops). The names of deferred tools, which have a rate of their own (ADR-0016), form segments apart from the rest zone they sit in: they share its place in the cache split, and its cost is divided between them and the other text by tokens. Every item in a segment was carried by the same Requests, so pricing happens once per segment rather than once per item. A Stream usually has a handful of segments and hundreds of items. Ingest stores:

- each segment and its items with their characters, and the segment's cost per character over its whole loaded range;
- each Request's characters per zone, the names counted as a zone, and a running sum of its Stream's cost per character in each, in time order.

A segment's cost per character over a Period is then the running sum at the Period's end minus the sum at its start. A segment entirely inside the Period uses its stored total, and only segments cut by a Period edge need the two lookups. This is exact for any Period edges, and it does not depend on the timezone. The Startup ledger owns these tables: ingest calls it for the Streams it changed, and its read interfaces (`report`, `charge_items`, `price_slice`) don't change.

Three things are worked out per load, because they depend on the Period or on filters:

- the Prompt tier surcharge, which depends on which items are unused over the Period, or over the 30 days up to its end when it is shorter (ADR-0003);
- the Project a Stream is charged to, which is the Project of its first Request in the Period;
- Explore's prices and those of `startup show --by` (`price_item`, one item's cost on each Request of a slice), which narrow each Request's cost by the filters and so compute rates from the stored characters per zone.

Every figure equals what the per-load computation gave.

## Considered Options

- **Keep pricing on every load and only cache results**: the first load of each Period stays slow, and every ingest with a change clears the cache.
- **One row per Request and item**: simple to sum, but many times larger than the parts it replaces.
- **Join each item's loaded range to the Requests at load time**: exact, but slower than pricing in Python, because the join still pairs every item with every Request that carried it.
- **Per-segment sums per local day**: about as fast, but Periods could only start and end on whole local days, and a `timezone` change would have to rebuild the table.

## Consequences

- Ingest does the pricing work for changed Streams, so an ingest with changes takes a little longer.
- The store stays independent of the timezone: changing it rebuilds nothing.
- The queries still over about 1 s after this are kept as computed results (#236), in the `computed_results` table. Each is valid only for the data it was computed from: a stamp read before computing is checked in the saving transaction, and every change to that data clears the table in its own transaction. A read never fails or waits for an ingest because of them, and results are stored as JSON. The Drains list keeps one per detector (#285), and the figures learned on first read are kept the same way (ADR-0003).
