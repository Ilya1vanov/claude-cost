### Fixed

- A Spotlight's total in `claude-cost spotlight list` no longer shows a plus sign, so an empty one reads `$0.00` and not `+$0.00`.
- `spotlight include`, `exclude`, `remove` and `restore` with several arguments now change all of them or none: if one argument fails, the earlier ones are no longer left changed.
