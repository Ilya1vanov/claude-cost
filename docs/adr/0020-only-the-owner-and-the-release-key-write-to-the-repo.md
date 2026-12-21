# Only the owner and the release key write to the repo

The repo is public, and anyone with write access could start the Release workflow, push `develop`, or read `RELEASE_DEPLOY_KEY` from a workflow run on a branch of their own and use it to get past the rulesets on `main` and `v*` (ADR-0014). Repository secrets reach a workflow on any branch, so the rulesets alone did not keep `main` safe. Now:

- **The owner is the only collaborator.** Only the owner can start a workflow, push a branch or reach a secret. Everyone else contributes through forks.
- **Ruleset "lock develop"** blocks creating, updating and deleting `develop`. Its bypass is the repository Admin role, so the owner lands work by pushing, and the deploy key, so the Release can push its release commit.
- **Ruleset "protect develop history"** blocks deleting `develop` and force-pushing to it, with no bypass. Every agent acts with the owner's login (ADR-0014), so this is the only thing that stops an agent from rewriting `develop`. A Release only adds commits on top.
- **Actions are pinned to a full commit SHA**, with the tag in a comment, and the repo allows only GitHub's own actions and `astral-sh/*` and requires SHA pinning. A moved tag cannot run new code next to the deploy key.
- **Workflows on fork pull requests run only after the owner approves them**, with a read-only token and no secrets. No workflow uses `pull_request_target`, which would run fork code with secrets and a write token.

## Considered Options

- **Keep other collaborators, and move the deploy key into a `release` environment** limited to `develop` with the owner as required reviewer: needed only while someone else can write, and an agent with the owner's token can approve the deployment anyway.
- **Require the Check before a pull request merges into `develop`**: the rule would sit in the ruleset the owner bypasses, so it would bind only the owner's own pull requests. Left out for now.

## Consequences

- Adding a collaborator with write access reopens the hole: they can read the deploy key from a branch. Do it only together with an environment-scoped secret.
- The owner's login, and so every agent, can still push `develop`, start a Release and bypass "lock develop". The Release still starts only once the owner agrees (ADR-0014).
- Updating an action means replacing its SHA and tag comment by hand.
- The rulesets and Actions settings live in GitHub, not in the repo: the owner sets them up by hand.
