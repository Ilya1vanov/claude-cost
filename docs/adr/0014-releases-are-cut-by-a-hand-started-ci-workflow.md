# Releases are cut by a hand-started CI workflow

A Release is one CI workflow, started by hand with `gh workflow run release.yml`. It takes no inputs, runs the Check on the tip of `develop`, works out the version from the commits since the last Release with `next-version-command`, merges the Changelog fragments, commits `release: claude-cost vX.Y.Z` on `develop`, tags it, fast-forwards `main`, builds the wheel and creates the GitHub Release. Only the workflow, through a deploy key, can move `main` or create `v*` tags. ADR-0007 stands: the Release is still a `vX.Y.Z` tag on `main` with a wheel.

Before, the agent worked out the version, wrote the Changelog entry, tagged and moved `main` on its own machine, and CI only checked the tag. That split disagreed with the Git standard plugin's release skill, and nothing on the server stopped `main` or a tag being pushed by hand.

## Considered Options

- **A release PR from `develop` into `main`**: leaves the release commit only on `main`, so `develop` has to be merged back or drifts.
- **release-please**: adds a bot and a standing release PR for a repo with one maintainer.

## Consequences

- The agent offers a Release and starts the workflow; it never tags or pushes `main`.
- All steps run in one job: a tag pushed with CI's token would not start another workflow. A re-run after a failure finishes the Release where it stopped.
- The deploy key is a write key, and the rulesets on `main` and `v*` list Deploy keys as the only bypass, so it must be the repo's only write deploy key. There is no user bypass: every agent acts with the owner's login. The escape hatch is disabling a ruleset for one push.
- The Changelog takes the `## [X.Y.Z]` format, fed by fragments in `changelog.d/`. Older `## vX.Y.Z` entries stay.
