# CLI reads never ingest

Every reporting command used to ingest before it read the store. An active Claude Code session writes to its transcript all the time, including the session that runs `claude-cost`, so almost every command paid for an ingest and found the store changed. That ruled out keeping computed figures between runs. Now only `ingest`, `serve` and `root add` ingest:

- `ingest` reads new or changed transcripts, as before.
- `serve` ingests on start, on page loads that find the last ingest older than the refresh setting, and on Refresh.
- `root add` ingests only the root it adds, or every Data root when the store was never ingested, so that figures never leave out a configured root unnoticed.
- Every other command reads the store as the last ingest left it, `spotlight` included. It prints `Last ingest: <local date and time>` on stderr, in the configured timezone, next to the filter lines of ADR-0017. stdout and `--json` keep their shapes.
- A store that was never ingested, or that still needs the one-off re-read after an update, makes a read exit 1 with one `claude-cost:` line naming `claude-cost ingest`, and prints nothing on stdout.

## Considered Options

- **Keep ingesting on every read**: figures are always fresh, but a read pays for the ingest, and the store changes under every run, so nothing computed can be kept.
- **Ingest only when the last ingest is older than a threshold**, as the dashboard does: still slow and unpredictable for a script, and the threshold becomes one more setting to explain.
- **Put the last ingest time in `--json`**: agents would see it, but it changes JSON shapes that scripts rely on.

## Consequences

- A script or agent that wants fresh figures runs `claude-cost ingest` first.
- The figures a read prints can be older than the transcripts. The `Last ingest` line says by how much.
