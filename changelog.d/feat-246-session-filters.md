### Added
- `--since` and `--until` take a date or a date with a time (`2026-10-01T21:00`, read in your configured timezone unless it ends in `Z` or an offset), and `--period all` counts your whole history, on every command that has these flags. A date still counts the whole day; an `--until` time is left out.
- `claude-cost session list` and `claude-cost project list` show your Sessions and Projects with their cost, costliest first (last 7 days, 30 rows; `--top`, `--all`, `--sort`, `--json`). `session show <session>` takes the full id of a Session or of any of its transcripts, and `project show <project>` the printed name, the folder's path or the folder name Claude Code encodes it as. `show --by` splits one of them as on the other nouns.
- `--session <id>` on `list` and `show` of `startup` and `extensions` narrows the report to one or more Sessions, given by id or the id of any of their transcripts, with their Subagents but not their Side sessions or Forks. stderr echoes `Session:`, and `startup list --json` gains `sessions`.
- `show` of `startup`, `extensions` and `drains` tells a known item with nothing in the Period or Session from a name it does not know: it exits 0 with an empty result (`--json`: zero figures) and says on stderr when the item was last loaded, used or active.
- `--project <project>` on `list` and `show` of `startup` and `extensions`, and on `session list` and `project list`, narrows the report to the Requests filed under one or more Projects, given as to `project show`; a worktree is a Project of its own. stderr echoes `Project:`, and `startup list --json` gains `projects`.
- `--started-since <time>` on `list` and `show` of `startup` and `extensions`, and on `session list` and `project list`, leaves out the Sessions that began before it, such as those still running an old config. It takes the same forms as `--since`, and a Session's Subagents follow it. stderr echoes `Started since:`, and `startup list --json` gains `started_since`.
- `--session`, `--project` and `--started-since` on `drains list` and `drains show` narrow each finding's figures to the Requests they select, while Drains and Opportunities are still judged by your whole history: the learned figures, such as the Compact threshold, and which Startup items are unused stay as without them. A finding with nothing selected is left out of the list, and `show` leaves out the detail line and table. stderr echoes `Session:`, `Project:` and `Started since:`.

### Changed
- `startup list --json` gives `period.start` and `period.end` as a time with its offset when you give one, and as null with `--period all`.
- The deprecated `claude-cost drains --since` with a date in the future exits 2 instead of printing empty results.
- The Explore page over a short date range and `show --by` over a short Period no longer load every Request in the store, so they stay quick as your history grows. Their figures are unchanged.
- Project names are unique everywhere they are shown: two worktrees with the same repo and worktree name are told apart by the parent folder (`work/repo (fix)`), and a folder inside a worktree is shown as `repo (fix)/folder`.
- A text table keeps one line per row: any run of whitespace in a cell, line breaks included, prints as one space.

### Fixed
- A Project whose transcripts include one that started in another folder (a worktree's that began in the main repo) is named after its own folder.
