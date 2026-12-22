# A startup item is priced by what each request did with it

The Startup context sits at the front of the prompt, so a request normally reads it from the cache while it writes new conversation after it. A Startup item is therefore charged for what happened to its own tokens on each request that carried it: sent uncached at the input price, written at the write price, or read at the read price. The first request usually writes it, later ones read it, and a Cold write or a compaction writes it again. A Fork is charged only for its own requests. This gives one Startup context cost per item, and the items' parts of a request never overlap, so Explore can split spend by Startup item and still add up to the total, with one row for everything else.

Unused startup item shows one avoidable figure rather than a range: the item's Startup context cost, plus the Prompt tier surcharge its removal would have saved. The reads and writes are recorded in the transcripts, so what is left to estimate is mainly the item's token count (ADR-0016). That is why ADR-0006's objection to one figure, that it mixes measured reads with modelled effects, does not apply here.

A removed MCP server is not out of the prompt: its text stays until a compaction rebuilds the prompt (#251), and every Request until then pays for it. So a removal ends the server's parts at the Stream's next compaction after it, and never when the Stream does not compact again. A Subagent is its own Stream and follows its own compactions. A server that returns before then is in the prompt twice: both copies are charged, while its tokens per start stay the size of one. This was measured for server instructions and deferred tool names; the server's tool definitions follow the same rule without a measurement of their own.

## Considered Options

- **An equal share of each request's input cost**, as MCP result cost does (ADR-0012): simpler, but it charges Startup items for writing new conversation text, and a write costs many times a read.
- **Keep the low-high range of the Unused listing Drain**: its lower bound counted reads alone, so the Drain and the Startup context report would show different amounts for the same item.

## Consequences

- Startup context cost and Extension spend answer different questions about the same skill, agent or MCP server, and are never summed.
- A definition loaded through tool search is a cost of use and is left out; an MCP server that connects late counts from the request that first carries it.
- A compaction without a recorded removal ends nothing, so a Stream with no stored removal keeps its figures. One with a stored removal follows the rule even when its transcript is gone.
- The Drain was called Unused listing. Its id stays `unused-listing` in JSON and URLs until the next major release, because it is public API.
