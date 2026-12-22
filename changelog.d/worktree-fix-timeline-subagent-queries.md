### Fixed
- The Timeline of a Session with many Subagents loads in a fraction of the time. It used to look up every Subagent, Side session and Fork again for each Subagent, so the time grew with the square of their number; it now reads them once. The Timeline itself is unchanged.
