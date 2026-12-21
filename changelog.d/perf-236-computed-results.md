### Changed
- `drains`, `startup`, and the dashboard's Findings, Startup and Explore (grouped by Startup item) pages answer at once the second time you ask the same question. The results are kept in the store (up to 64 MB, least recently used first) and dropped whenever an ingest changes the data, or prices, settings or the time zone change.
