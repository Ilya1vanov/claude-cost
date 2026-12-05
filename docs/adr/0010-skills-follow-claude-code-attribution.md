# A request's Skill is Claude Code's `attributionSkill`: latest invocation wins, no stack

Claude Code writes `attributionSkill` on assistant transcript lines: it is set once a skill is invoked, switches to a skill invoked after it, and clears at the next prompt the user types; a Subagent inherits it from its session. We take it as the one Skill a request ran under, and nothing else, so the Skill Breakdown is single-valued and adds up to total spend with "(no skill)" included. As a result the request that invokes a skill still counts toward the skill before it, and when skill A invokes skill B, the requests after the call count toward B only. A request with no `attributionSkill`, as in transcripts from older Claude Code versions, has no Skill.

Skill invocations (Skill tool calls and typed skill slash commands) are counted separately, so a Skill can have cost but no invocation in a Period, or the other way round.

## Considered Options

- **A stack per Turn** (every skill invoked earlier in the Turn): an outer skill's cost includes the skills it called, but transcripts cannot tell a nested skill from one run after it, so a skill run later in the same Turn would be charged to the earlier one too, and the Breakdown would no longer add up.
- **Union of the Skill tool calls a request makes and its `attributionSkill`** (the earlier rule): a request counted toward several skills, and the calling request was charged to the skill it was only starting.
- **Rebuild spans ourselves from Skill calls and command prompts** when `attributionSkill` is missing: more skill spend in old Periods, at the cost of a second rule that can disagree with Claude Code.

## Consequences

- A skill's cost leaves out the skills it invokes; someone comparing it with a session's cost will see less.
- Old Periods show less skill spend than recent ones (noted under Limitations in the README).
- Unused listing still treats any Skill tool call or `attributionSkill` as a use; it does not read this rule.
- Changing the rule needs `claude-cost ingest --rebuild`.
