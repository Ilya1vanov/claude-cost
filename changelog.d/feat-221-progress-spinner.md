### Added
- A slow step with no known share, such as the last step of a read, "Working out costs", shows a spinner and the seconds it has taken on a terminal, after half a second. It keeps moving during one long step, and is erased when done.

### Changed
- Without a terminal, each step that runs past about two seconds prints its own plain line on stderr ("claude-cost: working out costs"), not only the first one.
