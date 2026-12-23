### Changed

- Opening a Drain or Opportunity after the Drains list is immediate, and filtering Explore or Sessions by one works out only that one.
- `spotlight list`, `spotlight show`, the Spotlight page and comparing Spotlights are faster on a large store.
- `today`, the daily cost chart and comparing Periods read only the days they show, so they stay quick as your history grows. Their figures are unchanged.
- Pages that show Session names load faster: the names are read once per page, without working out costs.
- `ingest` and `root remove` finish sooner: the first command or page that needs the Compact threshold or the Bare subagent context now works it out, once after each change to the data. `compact` shows its progress on stderr while it does.
- `ingest` finishes sooner when little has changed: it no longer opens transcripts that have not grown or shrunk.
- `root remove` and its preview are much faster on a large Data root.
- Explore by Extension opens sooner on a large store, and Session pages spend less time finding transcripts and Forks. The store is migrated once on update.

### Fixed

- A command or page with a Data root selection no longer fails with "database is locked" while an ingest is running.
- The Bare subagent context is updated when Subagent metadata arrives after its transcript.
- After a transcript shrank to nothing or to a partial line, later runs of `ingest` no longer clear the kept results every time, and no longer skip the start of that transcript if it grows past its old size.
- The preview of `root remove` no longer counts the Advisor calls of Requests that another root keeps.
