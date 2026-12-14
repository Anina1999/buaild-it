# FACTORY.md — BuAIld it

Draft. Filled in during the run.

## Seats

| Seat | Role | Runtime | Model | Effort | Why |
|---|---|---|---|---|---|
| Delivery Manager | manager | Claude Code | Claude Sonnet | medium | |
| Plan Author | planner | Claude Code | Claude Sonnet | high | |
| Plan Reviewer | plan reviewer | OpenCode + OpenRouter | DeepSeek V4 Pro 0813 (open-weight) | default | |
| Code Author | implementer | Claude Code | Claude Opus | high | |
| Code Reviewer | implementation reviewer | OpenCode + OpenRouter | DeepSeek V4 Pro 0813 (open-weight) | high | |

## How work flows

## How bad work is caught and fixed

## Measured costs

| Stage | Seat | Tokens / cost | Notes |
|---|---|---|---|

## Rehearsal (before kick-off)

One stage on a small stdlib-only HTTP service, in a separate test repository, 14.12.2026: 1 h 24 min end to end, no human input, plan review 1 cycle (3 minor findings), code review 1 cycle (0 findings), offline gate run by both the implementer and the reviewer.

| Seat | Model | Cost |
|---|---|---|
| Code Author | Claude Opus | ~$2.15 (API-equivalent, Claude Pro) |
| Plan Author | Claude Sonnet | ~$0.72 (API-equivalent, Claude Pro) |
| Delivery Manager | Claude Sonnet | ~$0.65 (API-equivalent, Claude Pro) |
| Plan Reviewer + Code Reviewer | DeepSeek V4 Pro 0813 | $0.69 (OpenRouter, billed) |

## What we reused

- Mandates: based on the Delivery team template from the BAND Library, regrouped under the four headings of the Starfield Labs mandate tutorial. Additions are marked [Factory addition].
- Mandate check: the Starfield Labs mandate tutorial describes the rules a mandate must follow. A small script, written for this project with an AI assistant (Claude), applies them: it flags endpoint paths, status codes, field names in code and superlatives, and checks the four required headings. All five mandates pass with 0 findings. The script is kept outside this repository.
- OpenCode as the runtime for the open-weight seats.

## Reproduce

