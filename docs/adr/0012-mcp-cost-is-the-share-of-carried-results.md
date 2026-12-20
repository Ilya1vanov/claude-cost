# An MCP server's cost is its carried results' share of each request's input cost

Claude Code records no MCP attribution like `attributionSkill`, so we estimate it. Each MCP tool result is sized in tokens from its text, using the shared estimator's rate for tool results (ADR-0016). It is carried in its stream from the next request until a compact or clear. On each request that carries it, the server is charged (its carried result tokens ÷ the request's input context) × the request's input cost (input, cache writes and cache reads). Output is never charged to it. Because this is a proportional share of the cost already recorded, it handles model rates, Prompt tiers and Cold writes, and never charges more than a request cost. MCP invocations are the server's tool calls.

## Considered Options

- **The request that makes the MCP call**: simple, but it charges the decision to call rather than the result, the rule ADR-0010 rejected for skills.
- **The request that reads the result, at full cost**: closer, but it charges a whole request for what may be a small result, and parallel calls charge one request to several servers at full cost.
- **Invocations only, no cost**: honest, but it cannot show which servers are expensive, which is the point.

## Consequences

- MCP result cost is an estimate: token counts come from the character length of the result as the transcript records it, and a result a Subagent summarises still counts at its full size in the Subagent's stream.
- Only a result's text is sized. An image block counts as about one token, so a server that returns images is understated; we do not estimate image tokens.
- A large result read once and then compacted costs little, while a small one carried through a long session costs more. That is intended: carrying a result is the cost.
- Filtering Explore by an MCP server keeps only its share of each request, not whole requests.
- Changing the rule needs `claude-cost ingest --rebuild`.
