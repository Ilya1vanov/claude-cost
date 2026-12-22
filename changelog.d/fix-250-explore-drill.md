### Fixed
- In Explore, the "sessions" link of a date row shows the same cost and requests as the row when a Drain or Opportunity filter is on. The link keeps the dates the row was judged over (`judged=` in its URL) until you choose other dates or remove the Date filter.
- The Unused startup item Drain's "Used elsewhere" column counts uses over the days "unused" is judged by, at least 30 up to the end of the Period. Over a short Period an item another Project used last week showed 0, as if it could be removed everywhere.
- `claude-cost drains list` and `drains show` say on stderr that avoidable figures are not additive, as `drains` alone did before it was removed. stdout and `--json` are unchanged.
- `claude-cost drains show unused-listing` suggests your own command with only the id replaced, so your other flags are not lost.
