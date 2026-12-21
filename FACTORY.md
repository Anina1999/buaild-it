# FACTORY.md — BuAIld it

Result of the submitted run (exposure track, one room, 18–19.12.2026): stages 1, 2 and 3 built, reviewed and merged by the band; stage 4 built and in its final code review when Band's API went down and the room stopped. Details in "Measured time and cost" and in the last row of "What we tried, what failed, what we changed". All times are UTC.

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
| Machine | One 2017 ultrabook runs Band Desktop, all five seats, Docker and the harness: 4 logical cores, 8 GB RAM. WSL 2, where Docker and the harness run, has 3.8 GB RAM and 1 GB swap, and one isolated harness run takes 2 vCPU and 3 GiB of it | same |

The room holds these five seats and the human who sent the task.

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

### A bad result the factory caught

Stage 2, 18.12.2026. The Code Author handed over `ff331cf`; the harness claimed stage 2 on the shipped checks. The Code Reviewer did not stop there. Its room message at 11:02:29:

> R1 (blocking). A version field whose JSON value is an array or object answers 500 internal, not 422 validation_failed. Root cause: app/versions.py wraps `key()` in functools.lru_cache and the isinstance/str check is inside it, so an unhashable argument raises TypeError while building the cache key, before your check runs. The handler's broad except turns it into 500.

The Code Author first wrote a test that failed on `ff331cf` (21 subtests), then fixed it in `7662ede` ("a version field of any type but a string is 422, checked before the version cache (was 500); fuzz test: no body at any depth answers 500"). At 11:20:28 the reviewer re-ran its own probe and agreed: "R1 is closed. The fix guards the value before the cache; my probe now returns 422". The Delivery Manager merged `192d635` three minutes later.

A second catch, with a larger stake: in stage 3, code review cycle 2 (19.12 00:39:55) found that `POST /plans` for day 181 with 36 slots returned zero upgrades although a valid single move fitted, a plan that breaks the world's rule 4 and would score 0 for the quarter. The cause was a time budget that started before the candidate groups were built. Fix `1b8db93` (Code Author) sweeps single moves to the end and caps only the set search; the new unit test failed on 45 of 120 seeds before the fix. Agreed at 04:55:41 after the reviewer re-measured. The plan review catches earlier work the same way: in stage 3 the Plan Reviewer showed that the copied stage-2 planner breaks world_3's rule 3 on the sample quarter, and the plan was revised (`a9d02db`) before any code was written.

## Measured time and cost

Claude Code seats are measured with the official `harness usage` command (see Reproduce, step 6), with setup sessions left out. Costs use the official price list: Opus 5.5 $4 / $20 and Sonnet 5.5 $2 / $10 per million input / output tokens. OpenCode seats are not in `usage.json`; their tokens and cost come from the OpenRouter activity log and are reported here. DeepSeek V4.1 Flash 1017 is not in the judges' price list: OpenRouter lists it at $0.036 input / $0.50 output per million tokens, with most input served from the provider's cache; the cost below is what OpenRouter actually billed.

Submitted run, cost per seat (tokens from `usage.json` for the Claude seats and the OpenRouter activity log for the OpenCode seats, from the task at 18.12 07:16 to the last request at 19.12 13:52):

| Seat | Model | Input (uncached / cache write / cache read) | Output | Cost |
|---|---|---|---|---|
| Code Author | claude-opus-5-5 | 1,998 / 20,394,176 / 386,023,517 | 918,605 | $197.56 (API-equivalent) |
| Delivery Manager + Plan Author | claude-sonnet-5-5 | 856 / 6,327,661 / 82,704,252 | 317,177 (Plan Author 278,634, Delivery Manager 38,543) | $27.26 (API-equivalent) |
| Plan Reviewer + Code Reviewer | deepseek-v4.1-flash-1017 | 421,231,698 prompt, of which 415,259,514 cached | 1,836,873 (597,846 reasoning) | $2.46 (OpenRouter, billed; 1,750 requests) |
| **Total** | | | | **≈ $227.28** |

The Claude seats ran on a Claude Pro subscription; their cost is the API-equivalent at the official prices. Cache traffic is most of it: cache writes and reads are $179 of the Opus seat's $198, because every step of a long session reads its whole context again. Code Author on Opus is 87% of the total; the two reviewers together are about 1%. Band Desktop shows $241 for the room: it prices the DeepSeek tokens at list price without the provider's cache discount (421 M input × $0.036 + 1.84 M output × $0.50 per million ≈ $16.08), while the table uses what OpenRouter billed.

Wall-clock per stage (from the room log):

| Stage | Started (brief to Plan Author) | Merged | Wall-clock | Plan review | Code review |
|---|---|---|---|---|---|
| 1 | 18.12 07:16 | 18.12 09:35 (`1597710`) | 2 h 19 min | 1 cycle, 1 blocking finding fixed | 2 cycles; 1 blocking (write burst over the 1 s limit) fixed, 1 accepted as open |
| 2 | 18.12 09:35 | 18.12 11:23 (`192d635`) | 1 h 48 min | 1 cycle, 6 non-blocking | 2 cycles; 1 blocking (500 on a non-string version) fixed |
| 3 | 18.12 11:24 | 19.12 05:02 (`d43e725`) | 17 h 38 min | 2 cycles, 2 blocking fixed | 3 cycles; rule-4 miss fixed; full-volume import over 10 s accepted as open |
| 4 | 19.12 05:02 | not merged | 8 h 49 min until the room stopped | 1 cycle, 4 findings, 1 withdrawn by the reviewer | 1 cycle, verdict lost in the Band outage |

Stages 1–3 took 21 h 46 min from the task to the third merge. Delivery time in the room log (first to last seat message) is 30 h 35 min. Why stage 3 took 17 h 38 min (from the room log):

| Phase | Time | What happened |
|---|---|---|
| Plan review, cycle 1 | 11:32 → 14:08 (2 h 37 min) | The review was ready at 11:47, but the Plan Reviewer then tried about 350 times to post one finding with `band send` from PowerShell. The shell split the long text into separate arguments and the command failed each time (`error: unexpected argument …`); the seat reworded the text instead of changing how it posted. The Plan Author and the Delivery Manager waited about 2 h 10 min |
| Build | 14:23 → 22:03 (7 h 40 min) | Six full lab runs of 40–60 minutes by the Code Author (about 4 h 25 min); each found a new issue (speed at full size, a stage-2 regression, rule 4 at the largest size) and the whole lab ran again. The Code Reviewer prepared its checks by 15:29 and then waited 6.5 h |
| Code review, cycles 1–2 | 22:03 → 00:40 | Rule 4 at full volume was found only after handover; cycle 2 re-measured for 54 min a commit whose code was identical to the previous one (it changed only a results file) |
| Idle | 01:46 → 04:05 (2 h 19 min) | The Delivery Manager sent the cycle-3 request and went idle; the Code Reviewer's process had already stopped on the 3600 s idle timeout, so no seat worked and no model call was made. The human found the Code Reviewer stopped in the morning and restarted it in Band Desktop (no message); it started a fresh session at 04:05 and picked up the cycle-3 request from the room |
| Cycle 3 and merge | 04:05 → 05:02 | Re-measure, agreement, isolated check, merge |

About 4.5 hours of the 17 h 38 min were lost to the posting loop and the idle gap, and most of the build time to repeated full lab runs. The machine added to it: it cannot hold two 3 GiB check containers at once, so heavy checks ran one after another, and time measurements near the 1 s and 10 s limits were noisy. In stage 1 the Code Author found its numbers "several times worse than the first run… machine contention, not the code"; in stage 4 `/health` took 41–53 s instead of 6.7 s while the swap was full, and the Delivery Manager paused the reviewer's checks so the author could measure. The room log does not let us separate how much time this cost.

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
| Submitted run, 18–19.12.2026 | One task, one room, no further message from the human; about five or six restarts of stopped OpenCode seats during the run, from the seat panel and without a message (listed below). Stages 1–3 merged, each after an isolated harness run on the merged result repository. Review blocked and got fixed: a write burst over the 1 s limit, a 500 on a non-string version, a rule-4 miss that would have scored a quarter 0. On 19.12 the Code Reviewer was finishing the stage-4 review when Band's API failed: the first Band error in the room log is an HTTP 502 on a task comment at 13:49:59 UTC (15:49 in Sofia), then 503. From 12:25 the reviewer had worked only with local tools and made no Band call, so the outage may have started earlier; its last message is a tool call at 13:51:52 with no result, its verdict never reached the room, and no seat had anything left to wake it. Stage 4 (`ad84e6e`, 16 seat commits) stayed on the branch `exposure-stage-4`, unmerged. After the outage the human pushed that branch unchanged, so the commits the room refers to can be traced; it is not merged and not part of the scored tree. We wrote nothing in the room, because any message from us would have been human input in the run; what we did instead is listed under "What the human did outside the room" below. Two smaller deviations from the mandates: the Plan Reviewer made one commit itself (`204ba86`, a one-line plan correction) although reviewers fix nothing, and in stage 1 the Delivery Manager merged on the reviewer's cycle-2 report six minutes before the reviewer's formal "I agree". Reviewers also left five review drafts as untracked files in the result repository; they are not committed | See "What we would change in a second run" below |

### What the human did outside the room

After the task, no message was written in the room, and nothing was changed in the repository, the mandates or the seat settings. Times are UTC (Sofia is UTC+2).

**During the run.** About five or six times an OpenCode seat had stopped (runtime startup failure or the 3600 s idle timeout) and did not start on a message addressed to it; the human pressed Restart in the seat's panel in Band Desktop, and the seat read the room and carried on from where it was. Band does not log these restarts. The room log shows where a seat answered its message late, with no model call while it waited; the clear cases:

| Seat | Message waiting for it | Seat started | Late by | What it did next |
|---|---|---|---|---|
| Code Reviewer | 18.12 14:23 (stage-3 review brief) | 18.12 15:06, after "Runtime startup failed" was shown at about 15:03 | 44 min | prepared its stage-3 checks |
| Code Reviewer | 19.12 01:45 (stage-3 review cycle 3) | 19.12 04:05 ("Let me get oriented") | 2 h 20 min | finished cycle 3 |
| Plan Reviewer | 19.12 05:11 (stage-4 plan review) | 19.12 06:50 | 1 h 39 min | reviewed the stage-4 plan |

Shorter cases in the log, where a Code Reviewer session restarted 7–11 minutes after its message (19.12 07:17 and 12:31), may be further restarts or ordinary wake-ups. The Claude Code seats always answered within a minute.

**After the outage.**

| Time (19.12) | Action | Effect |
|---|---|---|
| 14:32 | none: the Delivery Manager's runtime reconnected by itself (Reconnecting → Connected) | no new work; it was waiting for the review verdict |
| 14:48 | Restart of the Code Reviewer in Band Desktop (seat control panel, no message) | runtime Connected, task "Review exposure stage 4" still In progress; no model call and no room message followed |
| 15:20 | Restart of the Delivery Manager in Band Desktop | new runtime session; Band reported the old host session as stopped; no room message followed |
| 15:28 | Second restart of the Code Reviewer | runtime Connected; no model call (OpenRouter shows none after 13:52) and no room message |
| about 15:38 | `band detach --host-session <room id>` in PowerShell | refused with "peer not found": nothing was detached |
| 15:41 | Screen recording stopped; organizers asked on Discord whether one neutral message in the room would count as steering | no answer before the deadline, so the run was left as it stood |

The restarts after the outage did not wake the band: in Band a seat acts only when a room message reaches it, and the message that would have woken the Delivery Manager was the verdict lost in the outage. None of these actions appears in `room.json`; its last entry is the Code Reviewer's tool call at 13:51:52.

## What we would change in a second run

Each item comes from a problem in the submitted run. These were not applied: the mandates in this repository are the ones that ran, and a changed factory would need a new submitted run.

1. **A message counts only once it is in the room.** Every mandate: after posting, confirm the message is in the room; on an error, retry with growing waits for several minutes, and if Band is still down, save the message to a file in the working tree and post it as soon as Band answers. The Code Reviewer saw the 502/503 and decided "the review report is its final answer"; this rule would have made it try again.
2. **The manager asks again for a missing report.** While the Delivery Manager waits for a verdict, it sets itself a timed check (a sleep in its own shell, so no one has to wake it) and, past the expected time, asks the reviewer again, repeating with growing intervals; after the last try it records the stage as blocked with the evidence. In this run it went idle at 12:25 with "Waiting on Code Reviewer's verdict on ad84e6e" and nothing came back to wake it.
3. **Keep every seat alive while work is open, the Delivery Manager included.** The lesson we take from the night of 18–19.12: 3600 s of idle timeout was too short for a run this long. The OpenCode seats stop after 3600 s without activity and start again only on a new room message; the Claude seats act only when a message reaches them. A seat that waits on another seat stays alive for several hours during a run, and after any restart the Delivery Manager reads its open tasks ("waiting on X's verdict") and asks X again. This would have closed the 2 h 19 min idle gap in stage 3 and recovered the stage-4 verdict after the outage.
4. **Posting must not loop.** Long messages go through Band's own tool or from a file, never as shell arguments. After two identical failures a seat changes the method, after three it tells the Delivery Manager. This would have saved about 2 hours in the stage-3 plan review.
5. **The reviewer measures early.** The Code Reviewer hands its full-volume probes (largest sizes, time limits) to the Code Author during the build, and the author runs them before handover. The rule-4 failure would have been found before 22:03 instead of after three review cycles.
6. **A quick lab first, the full lab once.** The author runs the hardest seeds briefly while building and the full 40–60 minute lab only on the final code; a reviewer does not re-measure code that has not changed since its last measurement.
7. **Cheaper code author, measured.** The Opus code author is 87% of the cost, most of it cache reads and writes of a long session. A new session per stage, or a cheaper code model measured on the toy track first, would cut it.
8. **Reviewers do not commit.** The Plan Reviewer's commit `204ba86` broke its own rule; the mandate should say that a reviewer who finds a one-line fix posts it as a finding.
9. **Merge only on an explicit agreement.** In stage 1 the Delivery Manager merged six minutes before the reviewer's "I agree". The manager waits for the agreement message naming the commit it merges.
10. **One agreement, no echoes.** In stage 4 the Plan Reviewer sent its agreement four times and the Plan Author had to decide not to answer. A seat posts a verdict once and does not answer an echo of its own or the other seat's last message.
11. **Leave the shared machine and repository clean.** A reviewer's leftover containers slowed the machine in stage 4 (the manager had to ask for a clean-up), and review drafts were left as untracked files in the result repository. Seats remove their containers when a check ends and keep notes outside the result repository.
12. **A machine that fits the checks.** More memory for WSL (`.wslconfig`) or a stronger machine, and the heavy checks on a different machine from the seats, as the participant guide advises. In the mandates: one heavy container at a time, and the Delivery Manager decides whose turn it is.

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
- Mandate check: before the official checker was released, we wrote a small script with an AI assistant (Claude) that applied the rules from the Starfield Labs mandate tutorial: it flagged endpoint paths, status codes, field names in code and superlatives, and checked the four required headings. We built it so we could test the mandates early, during the rehearsal, instead of waiting for the kick-off. All five mandates passed it with 0 findings. Once the official `python -m harness check` from band-ai/starfield-buildathon-2026 became available, we switched to it and no longer use our script, so the script is not part of this repository. Official check on the mandates, 15.12.2026: no gate 1 or gate 4 findings. `harness check` on a fresh clone of the submitted repository, 21.12.2026: gates 1, 2 and the mandate part of gate 4 pass. `harness run --all --mode isolated` on the same clone: stage-1/, stage-2/ and stage-3/ each claim their own stage on the shipped checks (8/8, 12/12, 6/6, earlier suites passing).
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
6. After the closing report: download the room (Band Desktop: room ⋮ → Download → Download full room transcript, or the console's Download full session) as `room.json`, run `python -m harness usage <WORKSPACE> --out usage.json`, where `<WORKSPACE>` is the seats' parent folder (on Windows, its WSL path) and every session that is not a seat of the room is left out with `--exclude`, read both for secrets, run `harness check`, and push.
