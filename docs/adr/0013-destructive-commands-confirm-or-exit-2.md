# A destructive command confirms on a terminal and otherwise needs a flag

Agents and scripts run `claude-cost` with no terminal, and a prompt that reads a closed stdin used to report "cancelled" and exit 0, so the caller could not tell a refusal from success. Every command that deletes or replaces what cannot be rebuilt (`update`, `uninstall`, `root remove`, `spotlight delete`, and any new one) now prompts only when stdin is a terminal. Without one, it changes nothing, prints one `claude-cost:` line naming the flag to add, and exits 2, a usage error. The flag that skips the prompt is `--yes`; `uninstall` takes `--purge` or `--keep-data` instead, because there the answer is which data to keep, not whether to go on. `root remove` and `spotlight delete` also take `--dry-run`, which prints what would be removed on stdout, changes nothing and exits 0.

## Considered Options

- Exit 0 with "cancelled" (the old behaviour): a script sees success when nothing happened.
- Act without asking when there is no terminal: an agent could delete a Spotlight or a Data root's requests by accident.
- A global `--no-input`: more surface for no gain, because the terminal check already covers every case.
