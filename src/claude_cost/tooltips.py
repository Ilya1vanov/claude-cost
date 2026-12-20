"""Hover-tooltip wording for dashboard metrics, keyed by metric and worded from GLOSSARY.md.

One source for every page, so a metric is explained the same way everywhere. Keys are the
Cost component names, plus the Cache metric names (lower case).
"""
from __future__ import annotations

_5M = ("Subagents and other background requests (forks, compaction) always use the 5-minute "
       "cache by default. The main conversation also uses it on an API key, or once a "
       "subscription runs past its included usage.")
_1H = ("Your main conversation, on a Claude subscription within its included usage. The cache "
       "survives breaks of up to an hour, so a short break doesn't trigger a Cold write.")

TOOLTIPS = {
    "startup estimate": ("Estimated: Claude Code does not record the tokens of each startup item. Each one is "
                         "measured by its characters at the model's characters-per-token rate and priced from "
                         "what its requests billed, so a leading ~ means about, not exact."),
    "extensions": ("Rows can add up to more than total spend, because one request can count toward a "
                   "skill, an agent and an MCP server. MCP cost is an estimate from result size."),
    "sessions": ("Sessions that made at least one request in the period. A Session is one logical "
                 "conversation, which may span several transcripts through resumes and clears."),
    "turns": ("Prompts you typed into a session, including slash commands and messages queued "
              "while Claude was working. Tool results, compaction summaries, hook output and "
              "Subagent messages are not Turns."),
    "requests": "Billed API calls in the period, each counted once however many transcripts hold a copy.",
    "subagents": ("Subagent runs that made at least one request in the period, nested ones included. "
                  "Their requests and cost are already part of Requests and the Session's cost."),
    "avg concurrency": ("How many Sessions were working at once, on average. Time is cut into 5-minute "
                        "slots; a Session counts in a slot if it or one of its Subagents made a request "
                        "in it. Only slots where at least one Session was working are averaged, so idle "
                        "time doesn't pull it down."),
    "peak concurrency": ("The most Sessions working at once in any single 5-minute slot of the period. "
                         "A Session counts in a slot if it or one of its Subagents made a request in it."),
    "subagents / session": ("Subagent runs per Session in the period, nested ones included; "
                            "Sessions that launched none still count."),
    "sessions using subagents": ("The share of Sessions in the period with at least one Subagent run in it, "
                                 "telling a few heavy users apart from every Session using some."),
    "per turn": ("The component's cost divided by the Turns in the period. A flat cost per Turn "
                 "with a falling total means less usage, not savings."),
    "input": "The uncached input tokens of requests, at the list price.",
    "output": "The output tokens of requests, at the list price.",
    "cache write (5m)": _5M,
    "cache write (1h)": _1H,
    "cache read": "Context read back from the prompt cache, the cheapest kind of input.",
    "web search": ("A flat fee per search for the web searches a request ran. It is charged per search, "
                   "not tokens, so it does not grow with prompt or output size."),
    "hit ratio": "Share of the prompt that was read from the cache instead of written or sent uncached.",
    "cold writes": ("A cache write that rebuilds context the cache already held before it expired. "
                    "Shown as its cost and the number of requests that made one."),
    "cache loss": ("The cost paid for cold writes beyond what reading the same tokens from the cache "
                   "would have cost; it counts every cold write, avoidable or not."),
    "warm writes": "A cache write of context that is new to the session, as the conversation grows.",
    "5m writes": _5M,
    "1h writes": _1H,
}
