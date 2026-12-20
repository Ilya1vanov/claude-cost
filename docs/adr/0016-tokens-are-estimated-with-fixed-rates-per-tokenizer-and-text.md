# Tokens are estimated with fixed rates per tokenizer and kind of text

Transcripts record the text of each Startup item and tool result, but exact tokens only per request. One shared estimator turns characters into tokens at a fixed rate. For models on the newer tokenizer (Claude 4.7 and later) it is 2.8 characters per token for Startup items and 2.5 for tool results; for older models it is 3.6 for both. The tokenizer does not treat the two differently: tool results hold more code, paths and numbers, which break into shorter tokens. Every figure that depends on the estimator is an Estimated figure, shown with a leading `~`.

The newer rates were checked against billed input: 2.8 on Opus 5.5, Sonnet 5.5 and Haiku 5.5, and 2.5 on Opus 5.5 and Sonnet 5.5. The 3.6 rate for older models is carried over and was not checked.

## Considered Options

- **Scale the items so they add up to the first request's billed input**: hides missing records by inflating every other item. The gap is shown as Unaccounted tokens instead.
- **A rate that depends on each text's share of letters and spaces**: closer for a single text, but harder to explain.
- **Anthropic's token counting API**: much closer, but it needs an API key and sends prompt text off the machine, while the Update check is the only network call claude-cost makes. It may come later as an opt-in.
- **A logging proxy**: it sees only the billed total per request, which transcripts already record.

## Consequences

- MCP result cost (ADR-0012) uses the same estimator, so its amounts rise on newer models.
- A new tokenizer needs its own checked rates.
- The store keeps character counts, and the rate follows the model of the request that carries the text, so a Stream that changes model is sized correctly on both sides. A new rate never needs the transcripts read again: Startup context cost applies it when a figure is read, and the stored MCP shares are worked out again from the character counts.
- An unknown model gets the newer rate.
