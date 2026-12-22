# A startup item is priced by what each request did with it

The Startup context sits at the front of the prompt, so a request normally reads it from the cache while it writes new conversation after it. A Startup item is therefore charged for what happened to its own tokens on each request that carried it: sent uncached at the input price, written at the write price, or read at the read price. The first request usually writes it, later ones read it, and a Cold write or a compaction writes it again. A Fork is charged only for its own requests. This gives one Startup context cost per item, and the items' parts of a request never overlap, so Explore can split spend by Startup item and still add up to the total, with one row for everything else.

Unused startup item shows one avoidable figure rather than a range: the item's Startup context cost, plus the Prompt tier surcharge its removal would have saved. The reads and writes are recorded in the transcripts, so what is left to estimate is mainly the item's token count (ADR-0016). That is why ADR-0006's objection to one figure, that it mixes measured reads with modelled effects, does not apply here.

A removed MCP server is not out of the prompt: its text stays until a compaction rebuilds the prompt (#251), and every Request until then pays for it. So a removal ends the server's parts at the Stream's next compaction after it, and never when the Stream does not compact again. A Subagent is its own Stream and follows its own compactions. A server that returns before then is in the prompt twice: both copies are charged, while its tokens per start stay the size of one. This was measured for server instructions and deferred tool names; the server's tool definitions follow the same rule without a measurement of their own. A removed deferred tool, MCP or built-in, is treated the same way. A tool loaded in full and listed by name too counts once, but a name that returns after a removal, before the next compaction, is a second copy beside the definition.

A removal is not always recorded: a server or tool can be missing after a compaction without one. So every compaction ends each MCP server and deferred tool of the Stream, and the announcements after it start them again. Skills, agents, instruction files, reminders, the system prompt and built-in definitions keep counting.

- The boundary and what follows it are paired by their order in the transcript, not by time: an announcement is often stamped a fraction of a second before the boundary it follows. It counts from the boundary.
- Instructions and deferred names end at the boundary even when nothing at all is announced after it. In the transcripts checked, what was not announced again was not sent.
- Tool definitions are recorded only after the first Request that follows the boundary, and count from the boundary, so that Request pays for them. Until such a record is read, the earlier definitions keep counting: its absence does not show that anything is gone. For the same reason the Stream's first such record counts from the Stream's start, even when a compaction came before it.
- Announcing a name again without a compaction changes nothing.

## Considered Options

- **An equal share of each request's input cost**, as MCP result cost does (ADR-0012): simpler, but it charges Startup items for writing new conversation text, and a write costs many times a read.
- **Keep the low-high range of the Unused listing Drain**: its lower bound counted reads alone, so the Drain and the Startup context report would show different amounts for the same item.

## Consequences

- Startup context cost and Extension spend answer different questions about the same skill, agent or MCP server, and are never summed.
- A definition loaded through tool search is a cost of use and is left out; an MCP server that connects late counts from the request that first carries it.
- A compaction ends what is not announced again only in a Stream whose later announcements were read, which the store notes per compaction. A Stream whose transcript was gone before that keeps its figures, except that a stored removal ends its parts at the next compaction. Deferred tool removals were not stored before, so such a Stream has none.
- Reading the later announcements and the deferred removals needs transcripts read again once. The store keeps the number of the latest change that needs this; a later one raises it.
- The deny rules of auto mode are stored apart from the rest of its reminder, both from the Stream's first such record. Reading it again replaces the whole row an older version stored, so the rules are not counted twice; where the transcript is gone the row stays whole.
- The Drain was called Unused listing. Its id `unused-listing` is public API, so it changed to `unused-startup-item` only in 1.0, where the old id fails and names the new one.
