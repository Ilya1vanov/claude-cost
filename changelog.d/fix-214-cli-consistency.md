### Changed
- An unknown Data root (`--root nope` on any command, `ingest --root nope`, `root remove nope`, `root rename nope x`) now exits 1 instead of 2 and still lists the configured roots. A name that matches nothing always exits 1; 2 stays for usage errors and refusals that need a flag.
- The deprecated `skills` now points at `extensions list --kind skill`, and prints `Period:`, `Kinds: skill` and `Data roots:` on stderr like the other reads.
