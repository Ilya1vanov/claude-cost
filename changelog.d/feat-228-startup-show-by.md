### Added
- `claude-cost startup show ITEM --by DIM` splits one Startup item by `root`, `project`, `date`, `model`, `subagent`, `branch`, `surface` or `component`: one row per value with the item's Startup context cost in that slice (estimated, `~`), requests and share of the item's cost, as text or `--json`. Each slice is priced separately, so a long Breakdown shows progress on stderr.
