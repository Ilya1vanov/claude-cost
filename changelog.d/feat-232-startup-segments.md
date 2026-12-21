### Changed
- The Unused startup item Drain loads faster, because ingest now prices Startup items once and stores the result, and the Drain reads that instead of pricing every stored part on each load. Its figures are unchanged. The update migration fills the stored figures for an existing store, so the first load after an update is not the slow one.
