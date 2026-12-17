# FACTORY.md — BuAIld it

Draft. Sections marked TODO are filled in from the toy run and the submitted run.

## Seats

Five seats in Band Desktop. Each mandate in `mandates/` is named after its seat and starts with the seat's harness, model and effort.

| Seat (exact name in Band) | Role | Harness | Model | Provider | Effort | Why |
|---|---|---|---|---|---|---|
| Delivery Manager | manager | Claude Code | `claude-sonnet-5-5` | Anthropic (Claude Pro) | medium | Reads, judges and routes; writes no code |
| Plan Author | planner | Claude Code | `claude-sonnet-5-5` | Anthropic (Claude Pro) | high | Turns a specification into a numbered, verifiable plan |
| Plan Reviewer | plan reviewer | OpenCode | `deepseek/deepseek-v4.1-flash-1017` | OpenRouter | high | Open-weight, a different model family from the author it reviews |
| Code Author | implementer | Claude Code | `claude-opus-5-5` | Anthropic (Claude Pro) | high | Writes all the code, so the strongest model goes there |
| Code Reviewer | implementation reviewer | OpenCode | `deepseek/deepseek-v4.1-flash-1017` | OpenRouter | high | Open-weight, a different model family from the author it reviews; reads images |

Each author is reviewed by a different model family, so a blind spot of one model is less likely to pass its own review. The reviewers run on a cheaper open-weight model; the author seats carry the expensive work.

### Seat settings in Band Desktop

| Setting | Claude Code seats | OpenCode seats |
|---|---|---|
| Where | This Device | This Device (OpenCode cannot run in a Docker Sandbox) |
| Working directory | absolute path of the result repository | same |
| Permissions | Permission mode: Auto (Runtime → Tool approvals) | Approval policy: Allow automatically |
| Customizations | Claude customizations: Use my Claude setup, with `~/.claude` emptied of everything that instructs a seat: no global CLAUDE.md, no skills, no custom commands, no MCP servers, no plugins except Band's own `band-peer`, no default model, memory moved out. Minimal credentials-only mode was not used: it runs Claude Code in bare mode, which accepts only an API key, and our Claude seats sign in with a Claude Pro subscription | no global AGENTS.md, no `opencode.jsonc`, empty memory |
| Idle timeout | not applicable | 3600 s (Settings → Runtime → Stop idle agents after; default 600 s). One harness run can take up to an hour, and a stopped seat restarts on its next message and reads its context from the room |
| Approvals and questions (Settings → Runtime, all seats) | Human approval wait: Deny after 5 minutes; Question timeout: 300 s. A permission ask or a question to the human that slips through is refused on its own, so the run never waits for a person | same |
| Git identity | `user.name` / `user.email` set per seat, so each commit shows which seat made it | same |

Only these five seats are in the room.

## How work flows

- The human sends one task per stage, or one task naming all four spec files. That task is the only human input. From dispatch to the Delivery Manager's closing report no seat asks the human anything or waits for a reply; a blocker is recorded as the stage's outcome with its evidence.
- The Delivery Manager adds every seat to the room before the first handoff and pastes the complete task and specification into every brief. Seats address each other with their `@handle` in the message text.
- Per stage: Plan Author writes the plan on the stage's branch → Plan Reviewer reviews it directly with the author → the Delivery Manager attaches the agreed version → Code Author builds while Code Reviewer prepares checks for every requirement → Code Reviewer reviews the committed revision and runs the checks itself → the Delivery Manager merges.
- A stage's spec is opened only after the previous stage folder is merged and final. The next stage starts as a copy of the previous folder (without a nested `.git`) and must keep working with what the previous stage produced.
- Each ticket gets its own working tree and branch, cut by the Delivery Manager from `main`.
- After the implementation review agrees, the Delivery Manager merges the branch into `main` with a merge commit and pushes both. No human merges, pushes or edits code under `stage-N/`.
- Merge conflicts go back to the Code Author, and the Code Reviewer reads the resolving commit before the merge is retried.
- Git history is never rewritten: no amend, rebase, squash or force push. A mistake is fixed with a new commit. The GitHub repository enforces this with a ruleset on all branches (block force pushes, restrict deletions), and only merge commits are allowed for pull requests.
- One heavy check (a harness run that builds and starts the service) runs at a time; seats do other work meanwhile.

## How bad work is caught and fixed

- **Two reviews by a second model family.** The plan is reviewed before any code exists; the code is reviewed against the plan and on its own merits. Reviewers fix nothing, and every finding needs a failure scenario.
- **Review against the specification, not the shipped tests.** The shipped checks are a sample of the graded suite. Every requirement in the spec, including limits on response time, load, restart and resources, becomes a numbered "Done when" line, and the reviewers report which lines they examined. Code written to pass a check rather than meet a requirement is a blocking finding.
- **The reviewer runs the checks itself** on the full commit hash the author posted, including the isolated-mode harness run (no outbound network, 2 vCPU, 3 GiB). A service that does not start in a clean container never ships.
- **Baseline.** Where the task gives a simulator or a starting policy, the Code Reviewer measures the result against it before agreeing.
- **Review cycles with a progress rule.** Two cycles directly between author and reviewer; after that the Delivery Manager grants further cycles only while each one closes a blocking finding. A finding closed and raised again is not progress. Escalation, each rung once: a measurement, a ruling on the design choice, a plan repair (at most two per stage). Ceiling: five cycles, after which the Delivery Manager ships the last version that passes the offline gate and lists every open finding in its closing report.
- **A broken tool is diagnosed, not replaced.** The member whose work caused the failure fixes it, and the same mechanism runs again.
- **No secrets in the room.** Tests use short fake tokens; no full token, key or authorization header is posted (the official check scans the room log for tokens and keys).

TODO after the run: one concrete bad result the factory caught, with the room message and the commit that fixed it.

## Measured time and cost

Claude Code seats are measured with the official `harness usage` command (see Reproduce, step 6), with setup sessions left out. Costs use the official price list: Opus 5.5 $4 / $20 and Sonnet 5.5 $2 / $10 per million input / output tokens. OpenCode seats are not in `usage.json`; their tokens and cost come from the OpenRouter activity log and are reported here. DeepSeek V4.1 Flash is not in the judges' price list: TODO add its OpenRouter price per million tokens.

| Stage | Seat | Model | Tokens (in / out) | Cost | Wall-clock |
|---|---|---|---|---|---|
| TODO | | | | | |

The Claude seats run on a Claude Pro subscription, with usage credits as the fallback when the 5-hour limit is reached; the table gives the API-equivalent cost and, separately, what was actually billed.

## What we tried, what failed, what we changed

| When | What happened | What we changed |
|---|---|---|
| 13.12.2026 | Started from the BAND Library Delivery template, written for interactive work: questions and stalls went to the user, review was capped at two cycles and then went to the user | Dark-run rule in every mandate (questions go to the manager, a blocker becomes the recorded outcome); review cycles continue while they make progress, up to five, decided by the Delivery Manager |
| Rehearsal, 14.12.2026 | One stage on a small stdlib-only HTTP service, in a separate repository: 1 h 24 min end to end, no human input, plan review 1 cycle (3 minor findings), code review 1 cycle (0 findings), offline gate run by both implementer and reviewer | — |
| After the rehearsal | Reviewers on DeepSeek V4 Pro 0813 | Decided: DeepSeek V4.1 Flash 1017, cheaper and faster, reads images (useful for the UI stage) |
| Kick-off repository, 15.12.2026 | Our offline gate said "only what the repository contains"; the official rules let builds fetch third-party dependencies | The gate forbids network only at run time |
| Kick-off repository | Gate 2 counts only `@handle` mentions typed in chat messages; our briefs could point at a path instead of carrying the spec | Mandates require typed `@handle` addressing and the full task and spec pasted into every brief |
| Kick-off repository | Review was against the plan; the graded suite is mostly held back | Review against every requirement in the spec, limits included; the reviewer runs the checks itself; the stage sequence and "one check at a time" are in the mandates |
| Toy track, 17.12.2026 | All four toy stages in one new room with no human input: 3 h 53 min from the task to the closing report, about $13.85 (table below). Plan review closed in one cycle per stage, with its blocking findings fixed in that cycle. Code review caught a service crash on a deeply nested JSON body at stage 4, fixed in a new commit and reviewed again. Every commit carries its seat's name, except one merge commit whose email the manager misspelled and reported itself. `harness check`: gates 1 and 2 pass. `harness usage` with the result repository as its workspace counted one of the three Claude seats, because session logs written on Windows name Windows paths | `harness usage` runs on the seats' parent folder, leaves out every session that is not a seat of the room with `--exclude`, and runs right after the closing report, before any seat session is reused |
| Submitted run | TODO | TODO |

### Rehearsal cost

| Seat | Model | Cost |
|---|---|---|
| Code Author | Claude Opus | ~$2.15 (API-equivalent, Claude Pro) |
| Plan Author | Claude Sonnet | ~$0.72 (API-equivalent, Claude Pro) |
| Delivery Manager | Claude Sonnet | ~$0.65 (API-equivalent, Claude Pro) |
| Plan Reviewer + Code Reviewer | DeepSeek V4 Pro 0813 | $0.69 (OpenRouter, billed) |

### Toy run cost

| Seat | Model | Output tokens | Cost |
|---|---|---|---|
| Delivery Manager + Plan Author | claude-sonnet-5-5 | 124,813 | $5.62 (API-equivalent, Claude Pro) |
| Code Author | claude-opus-5-5 | 98,467 | $7.87 (API-equivalent, Claude Pro) |
| Plan Reviewer + Code Reviewer | DeepSeek V4.1 Flash 1017 | 254,612 | $0.35 (OpenRouter, billed) |

Cache reads are the largest item, about $7.6 of the Claude cost: every step of a long session reads its whole context again.

## What we reused

- Mandates: based on the Delivery team template from the BAND Library, regrouped under the four headings of the Starfield Labs mandate tutorial. Additions are marked [Factory addition].
- Mandate check: before the official checker was released, we wrote a small script with an AI assistant (Claude) that applied the rules from the Starfield Labs mandate tutorial: it flagged endpoint paths, status codes, field names in code and superlatives, and checked the four required headings. We built it so we could test the mandates early, during the rehearsal, instead of waiting for the kick-off. All five mandates passed it with 0 findings. Once the official `python -m harness check` from band-ai/starfield-buildathon-2026 became available, we switched to it and no longer use our script, so the script is not part of this repository. Official check on the mandates, 15.12.2026: no gate 1 or gate 4 findings; final result TODO after the run.
- OpenCode as the runtime for the open-weight seats.

## Reproduce

1. Install Band Desktop (0.4.10 or later), Claude Code and OpenCode (enabled in Settings → Integrations, OpenRouter key in OpenCode's own auth). On Windows the harness and Docker run in WSL2: Python 3.12 or later, `pip install -r harness/requirements.txt`, `playwright install --with-deps chromium`.
2. Clone the kickoff repository and create an empty result repository with a `main` branch; protect it against force pushes and branch deletion.
3. Create the five seats with the names, models, effort and settings in the tables above, and paste each file from `mandates/` as that seat's instructions.
4. Add all five seats to one new room and start a screen recording.
5. Send the Delivery Manager one task: the absolute paths of the workspace, the kickoff checkout and the result repository, the track, the spec files in order, and how to run the harness. On Windows every seat, Claude Code and OpenCode alike, reaches the harness in WSL with one command, for example:

   ```
   wsl.exe -d Ubuntu -- bash -lc "cd /mnt/c/Users/ANI/Desktop/CLONE/starfield-buildathon-2026; . .venv/bin/activate; python -m harness check --track exposure /mnt/c/Users/ANI/projects/buaild-it"
   ```

   The parts are separated with `;`, not `&&`: in our test a Claude Code seat received `&&` from a Band message as `&amp;&amp;`.
6. After the closing report: download the room (Download full session) as `room.json`, run `python -m harness usage <WORKSPACE> --out usage.json`, where `<WORKSPACE>` is the seats' parent folder (on Windows, its WSL path) and every session that is not a seat of the room is left out with `--exclude`, read both for secrets, run `harness check`, and push.
