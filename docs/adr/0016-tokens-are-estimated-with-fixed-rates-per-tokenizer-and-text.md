# Tokens are estimated with fixed rates per tokenizer and kind of text

Transcripts record the text of each Startup item and tool result, but exact tokens only per request. One shared estimator turns characters into tokens at a fixed rate. For models on the newer tokenizer (Claude 4.7 and later) it is 2.8 characters per token for Startup items and 2.5 for tool results; for older models it is 3.6 for both. The tokenizer does not treat the two differently: tool results hold more code, paths and numbers, which break into shorter tokens. Every figure that depends on the estimator is an Estimated figure, shown with a leading `~`.

The name of a deferred tool breaks into much shorter tokens: it takes 1.7 characters per token on the newer tokenizer and 2.55 on the older. The rate covers the name only. The rest of its line, such as `: description`, takes the Startup rate.

The newer rates were checked against billed input: 2.8 on Opus 5.5, Sonnet 5.5 and Haiku 5.5, and 2.5 on Opus 5.5 and Sonnet 5.5. The 3.6 rate for older models is carried over and was not checked, except that both tokenizers were checked for names.

The name rates were measured (#251) by putting lists of 0, 50 and 200 made-up names in the prompt and taking the slope of billed input tokens (uncached, cache read and cache write) over characters, newlines excluded. The runs used Haiku 5.5 (newer) and Haiku 4.5 (older), and the rates are pooled over MCP and built-in name styles; Sonnet 5 matched Haiku 5.5 on the one style tried. Tolerance is about ±8% for MCP names. Short built-in names are undercounted, by about 10% (newer) and 20% (older).

## Considered Options

- **One ratio to the Startup rate for both tokenizers**: the measured ratios, 1.68 (newer) and 1.50 (older), differ by more than the spread between runs, so the name rate is set per tokenizer.
- **Scale the items so they add up to the first request's billed input**: hides missing records by inflating every other item. The gap is shown as Unaccounted tokens instead.
- **A rate that depends on each text's share of letters and spaces**: closer for a single text, but harder to explain.
- **Anthropic's token counting API**: much closer, but it needs an API key and sends prompt text off the machine, while the Update check is the only network call claude-cost makes. It may come later as an opt-in.
- **A logging proxy**: it sees only the billed total per request, which transcripts already record.

## Consequences

- MCP result cost (ADR-0012) uses the same estimator, so its amounts rise on newer models.
- A new tokenizer needs its own checked rates, the name rate included.
- The store keeps character counts, and the rate follows the model of the request that carries the text, so a Stream that changes model is sized correctly on both sides. A new rate never needs the transcripts read again: Startup context cost applies it when a figure is read, and the stored MCP shares are worked out again from the character counts.
- An unknown model gets the newer rate.
