# Data roots share one store, isolated by a filter

Several Data roots can be read side by side, for the same account or different ones, and the user picks which to analyse: one, some or all together. Their requests stay in the one store, each row tagged with its Data root, and isolation comes from filtering on that tag. The filter covers every view, including the baselines learned from history (Compact threshold, Bare subagent context, Unused listing) and Spotlight members. A Data root is identified by its path; its name is a unique, editable label. A Request is counted once, under the Data root the Ownership rule picks. When a Data root is removed, its rows are deleted.

## Considered Options

- **One SQLite file per Data root**: each one is physically separate and can be deleted on its own, but "all together" needs `ATTACH` across files. Ownership, Spotlights that span roots and Migrations would then each have to work across several stores.
- **One table set per Data root in a single store**: no real separation, and every query has to be written per root.

## Consequences

Seeing all Data roots together is a plain query, and a Request found under two roots is never double-counted. A Project with the same working directory under two roots is one Project. Separation is logical, not physical: one root's data shares a file with the others. Moving a Data root's folder makes it a new root.
