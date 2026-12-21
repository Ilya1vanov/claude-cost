### Changed

- A finding's own page opens faster: it now works out only that finding, not all of them.
- A finding's own page shows at most the top 100 sessions, subagents and requests, and says so above a table that is cut, such as "Top 100 of 2,431 by avoidable spend". The totals at the top still cover everything. Pages of findings that cover much of your history are far smaller.
- Every table on a finding's page is now sorted by avoidable spend, highest first (the lower figure of a range, then the upper one), then by attributed spend. Before, sessions and subagents were sorted by attributed spend and requests by time.
- "Subagents covered" has an Avoidable column when the finding has an estimate.

### Fixed

- The Wide subagent page no longer fails with a server error when one of the subagents is a fork. On every finding's page, a request or session whose avoidable spend cannot be estimated now says "not estimated" instead of $0.00.
- A finding's total avoidable spend is no longer shown as $0.00 when none of the requests it covers can be estimated, such as a Wide subagent finding that covers only forks. The Findings pages say "not estimated"; the dashboard and `claude-cost drains` say "n/a", and `drains --json` has `null` for `avoidable_low` and `avoidable_high`. A finding that covers nothing still shows $0.00.
