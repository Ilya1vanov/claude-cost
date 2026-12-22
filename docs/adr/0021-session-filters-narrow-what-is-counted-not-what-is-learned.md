# Session filters narrow what is counted, not what is learned

`--session`, `--project` and `--started-since` select the Requests a report counts. Drains and Opportunities also judge those Requests against what the user's history shows, and that part ignores the three filters:

- the Compact threshold, the Bare subagent context and the median first-request context are learned from every Request of the selected Data roots, whatever the Period;
- whether a Startup item is an Unused startup item is judged on every Session of its Project in the Period.

So `drains list --session <id>` answers "what did this Session waste, judged by my usual habits". Learning from the filtered Requests alone would call almost every item unused in one short Session, and would learn a Compact threshold from too few Requests.

A Data root selection does the opposite: it narrows the learned figures too (ADR-0011), because a Data root is a separate body of work, while a Session is a sample of one.

## Considered Options

- **Filter everything, as `--root` does**: one rule and one mechanism, but the verdicts would change with the filter and mean little on a small slice.
- **No Session filters on `drains`**: avoids the question, but "what did this Session waste" could not be asked.

## Consequences

- The temporary views that apply a Data root selection cannot carry these filters, because every query on the connection reads them, the learned ones included.
- A finding's figures under a filter are the part of the unfiltered finding that falls on the selected Requests.
