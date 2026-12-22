# Session filters narrow what is counted, not what is learned

`--session`, `--project` and `--started-since` select the Requests a report counts. Drains and Opportunities also judge those Requests against what the user's history shows, and that part ignores the three filters:

- the Compact threshold, the Bare subagent context and the median first-request context are learned from every Request of the selected Data roots, whatever the Period;
- whether a Startup item is an Unused startup item is judged on every Session of its Project in the Period, and over at least the 30 days up to the Period's end. Its cost is still counted in the Period alone. Many items are used every couple of weeks, so a 7-day Period would call them unused.

So `drains list --session <id>` answers "what did this Session waste, judged by my usual habits". Learning from the filtered Requests alone would call almost every item unused in one short Session, and would learn a Compact threshold from too few Requests.

A Data root selection does the opposite: it narrows the learned figures too (ADR-0011), because a Data root is a separate body of work, while a Session is a sample of one.

## Considered Options

- **Filter everything, as `--root` does**: one rule and one mechanism, but the verdicts would change with the filter and mean little on a small slice.
- **No Session filters on `drains`**: avoids the question, but "what did this Session waste" could not be asked.

## Consequences

- Reports that use nothing learned (`startup`, `extensions`, `session`, `project`) apply the filters with the temporary views that carry a Data root selection. `drains` finds everything first and then keeps the Requests the filters select.
- A query service narrowed by these filters refuses to read or store a learned figure, so a filtered one is never kept as the baseline.
- A finding's figures under a filter are the part of the unfiltered finding that falls on the selected Requests.
