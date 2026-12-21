# Avoidable spend is a range; the lower bound ranks

Some findings save more than their certain part. Oversized context saves the cache reads of the excess, and also the Cold writes that rebuilt it, an effect that is real but less certain. So we give a finding's avoidable spend an optional upper bound beside the conservative lower bound, shown as `$low–$high`, while sorting and ranking keep using the lower bound alone. A finding with no such uncertain part shows a single figure. Unused startup item is one: as Unused listing it was the first finding with a range, until ADR-0015 priced its writes and reads as one figure.

## Considered Options

- **One best-guess figure**: simpler to show, but it would mix measured reads with modelled effects and make rankings move whenever the model of those effects changes.
- **Lower bound only (as before)**: understates findings whose less certain effects can dwarf the reads.

## Consequences

- Wherever avoidable spend shows (Findings page, detail tables, CLI, per-request in the Session view), it can be a range, and the lower bound stays the figure everything is ordered by. Only rows of a finding's page that tie on it go by the upper bound, because Wide subagent's lower bound is always $0.
- An upper bound's per-request effects are counted once per request and split across a finding's rows by share, so rows still add up to the finding.
