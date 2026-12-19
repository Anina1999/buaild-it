# Lab results, stage 4 — the planner against stage 4's starting policy, and the limits

Plan units U5 (import and restart), U7 (the lab) and U8 (load). Stage 3's results, the
planner's history and its tuning stay in `stage-3/lab/RESULTS.md`; the planner's policy is
stage 3's, with stage 4's accepted exposures (below).

## How to run

From `stage-4/`, with the kickoff's virtualenv:

```sh
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-106 --control
python lab/run_lab.py --test-dir ... --seeds 101-103 --profile interrupted   # or shared, staggered
python lab/run_lab.py --test-dir ... --seeds 201 --size largest
python lab/run_lab.py --test-dir ... --seeds 101-104 --world 3              # or --world 2
```

Import and restart at full volume, in the image (`lab/limits.py`; the repository mounted at
`/repo`, an output folder at `/out`):

```sh
docker run --rm --network none --cpus 2 --memory 3g -v <repo>:/repo -v <out>:/out -w /repo/stage-4 <image> \
    python lab/limits.py build --shape skewed --revisions --save /out/s4-skewed.json
... python lab/limits.py build --shape spread --service /repo/stage-3 --save /out/s3-spread.json
... python lab/limits.py time /out/s4-skewed.json --repeats 1
```

The load check (`lab/load.py --revisions` against a running container) and rule 4 at full
volume (`lab/rule4.py`) are run as in stage 3.

## Policy (D12)

`planner.Regret` with stage 3's defaults (`slack=6`, `lam=0.0`, `cells=32`, `glance=3`,
`budget=0.05` s, `nodes=200`, `glimpse=0.2` s, `stop=0.3` s, `limit=0.8` s for sets; single
moves swept to the end). Stage 4 changes what is owed, not how plans are chosen: an
exposure accepted on the plan's day is left out of the groups (rule 4 does not count it,
DW29) and weighs nothing; a move that keeps an accepted exposure open is not counted as
opening a new one; weights and fix-by days follow the advisory's current severity.
`planner.baseline` is stage 3's walk with accepted exposures left off the list (DW34). The
blocked-team signal of D12(5) was not built: the control below shows no loss to recover.

## Held-out quarters (`world_4`, not used for tuning)

Each row plays one seeded quarter of the kickoff's `world_4.make_quarter` (amendments,
withdrawals, flags found late, late scans, acceptances, failed upgrades; `interrupted`:
half the teams away four days in twelve) against the service in process, ends with
`world_4.audit` (every record, the summary, reads of the past, and every stored
`(known, as_of)` pair), and scores with `held.quarter_score(loss, start_loss)`, where
`start_loss` is the same quarter played with `planner.baseline`.

| seed | size, profile | start_loss (baseline) | loss (chosen) | score | slowest plan s | broke |
|---|---|---|---|---|---|---|
| 101 | default | 220185377 | 98529799 | 55.3 | 0.248 | |
| 102 | default | 372378512 | 92147569 | 75.3 | 0.317 | |
| 103 | default | 238546021 | 66955678 | 71.9 | 0.122 | |
| 104 | default | 168584217 | 73032603 | 56.7 | 0.122 | |
| 105 | default | 457689799 | 100086207 | 78.1 | 0.309 | |
| 106 | default | 267631064 | 110134119 | 58.8 | 0.170 | |
| 101 | default shared | 310225037 | 104527247 | 66.3 | 0.259 | |
| 102 | default shared | 492931597 | 85268296 | 82.7 | 0.160 | |
| 103 | default shared | 326419572 | 71474222 | 78.1 | 0.198 | |
| 101 | default staggered | 300784133 | 106142126 | 64.7 | 0.296 | |
| 102 | default staggered | 483360593 | 97263700 | 79.9 | 0.317 | |
| 103 | default staggered | 315293788 | 70042930 | 77.8 | 0.123 | |
| 101 | default interrupted | 331109720 | 123286900 | 62.8 | 0.313 | |
| 102 | default interrupted | 511570632 | 109981475 | 78.5 | 0.308 | |
| 103 | default interrupted | 363305277 | 93754819 | 74.2 | 0.314 | |
| 201 | largest | 1235841921 | 384692568 | 68.9 | 0.312 | |
| 202 | largest interrupted | 1635240509 | 576350172 | 64.8 | 0.347 | |

Mean score 66.0 (6 standard), 75.7 (3 shared), 74.1 (3 staggered), 71.8 (3 interrupted), 68.9 and 64.8 (largest).
Every quarter passed `audit` for every policy (no `WorldError`), and on no row is the
chosen policy's loss above the baseline's. The baseline's own plans took up to 27 s at the
default size and 49 s at the largest (it is the lab's reference, never shipped).

Control: the chosen policy blind to acceptances (every exposure owed), on the six standard
quarters: 55.3, 74.9, 72.2, 56.0, 78.0, 59.5 (mean 66.0, the chosen policy's too); it also
passed every audit. Leaving accepted exposures off the obligation is what the spec says
rule 4 means (DW29); it changes losses only within noise here.

## Earlier stages still hold

The same service on `world_3` and `world_2` quarters, against stage 3's table:

| world, seed | start_loss | loss | score | stage 3's score |
|---|---|---|---|---|
| world_3, 101 | 214369797 | 83589722 | 61.0 | 60.9 |
| world_3, 102 | 335660615 | 69394487 | 79.3 | 79.5 |
| world_3, 103 | 170150028 | 46849135 | 72.5 | 72.4 |
| world_3, 104 | 154359368 | 58870899 | 61.9 | 61.7 |
| world_2, 101 | 53325461 | 22479141 | 57.8 | 57.8 |
| world_2, 102 | 53676761 | 20221310 | 62.3 | 62.3 |
| world_2, 103 | 53979363 | 18975301 | 64.8 | 64.8 |
| world_2, 104 | 50462466 | 18969880 | 62.4 | 62.4 |

## Import and restart at full volume (DW4, plan D11, U5(h))

Synthetic 180-day exports at the §2 volume (`lab/load.py`'s builder; 300 deployments of 30
packages, 100 packages, 3,000 releases, 600 advisories), with stage 4's traffic (every
advisory amended or withdrawn, flags dated back, 8 % of scans 1-14 days late,
acceptances): spread (15,706 records) and skewed (one heron package carrying every
advisory and most releases; 16,508 records). Each import and the restart after it ran in a
new container of the image (`--cpus 2 --memory 3g`, no network), on a host whose speed
varied about 2.5 times between quiet phases; every run is listed.

| document | import, s | restart, s | limit |
|---|---|---|---|
| `/4` spread, with its state (61.0 MiB) | 4.73, 5.05, 5.18 | 11.53, 10.53, 13.88 | import 10, restart 60 |
| `/4` skewed, with its state (69.3 MiB) | 6.52, 6.15, 6.15 | 21.02, 22.59, 21.24 | import 10, restart 60 |
| `/3` spread, from the repository's `stage-3/` (56.6 MiB), fully verified | 11.26, 28.80, 36.25, 19.11, 11.67 | 9.56, 12.71, 8.76, 7.62, 3.13 | import 10 (open, below) |

What got there, measured step by step on the skewed shape (import, fresh container, same
host phase where compared):

- Stage 4's first build replayed every record on trust: 34-50 s (a busy host), 15-16 s
  quiet. The profile: a late scan reworked its deployment from its first scan (32 s of a
  profiled 114 s), JSON read twice (records were JSON text inside JSON strings), a
  package's version cells rebuilt whole after every advisory change (906 rebuilds, 10.5 s
  of a profiled 26 s), every advisory of the hot package checked range by range in a
  rework.
- A late scan now reworks its deployment from its own day (the account up to that day
  stands); each package keeps its advisories' events in moment order; an advisory
  unchanged since the late day covers what the package's cells say now. Cells are cut and
  painted in place. Spellings, routes and coverage are cached. Masks decode a byte at a
  time. Replayed on trust, spread then took 4.6-8.2 s (fast host phase) and 11.5-14.5 s
  (slow), skewed 20-24 s (slow): still over the limit.
- So (the Delivery Manager's pre-ruling (a)) a `/4` document now carries the state its
  records made (`app/snapshot.py`), and import restores it instead of replaying. The
  records are kept as their log texts (JSON strings, read by the C decoder in one pass, not
  one by one); the keys table is restored in record order and each key answered from its
  record only when repeated; scans are written as what changed from the scan before.

## Load at full size (U8), commit 5e26d15

`lab/load.py --revisions` over HTTP against the image (`--cpus 2 --memory 3g`): 180 days of
history built through the API with stage 4's traffic, then reads, bursts of 50 at once,
export, import (the export sent back as it came), a `docker restart --signal KILL` and the
reads compared. Limit 1 s per request; the 0.5 s is this plan's aim.

| measurement | spread | skewed |
|---|---|---|
| 180 daily plans (18 or 6 slots), slowest / median | 0.516 / 0.339 s | 0.943 / 0.418 s |
| past and `known` reads (pages of 500 and 1, summaries), slowest | under 0.3 s | under 0.3 s |
| 50 reads of what was known (15 days and cuts), slowest | under 0.5 s | 1.202 s |
| 50 mixed reads and writes, slowest | under 0.5 s | 0.741 s |
| 50 late scans of one deployment, 50 acceptances | all applied, under 0.5 s | all applied |
| 50 plans for 50 days, slowest | 3.926 s | 1.839 s |
| export / import | 4.37 s / 5.77 s | 2.13 s / 6.66 s |
| memory at full size | 475 MiB | 572 MiB |
| restart to `/health`; reads after it | 6.1 s; equal | 10.3 s; equal |

The skewed daily plans were 0.49-1.89 s until rule 4's single sweep learned to skip the
moves a kept package's range rules out (the same moves taken, fewer refused ones tried).

## Import paths and what they trust

- **This service's own format, `exposure-state/4`, with its state:** the digest over the
  base, the records (their log texts), the floor and the state's text is checked; the
  state is restored, the records written to the log. A state that does not have one
  request, one idempotency key and one ordinal per record, or another floor, is `422`. The
  records stay the source of truth: a restart replays the log (on trust, as stage 3), not
  the state. A `/4` document without a state is replayed on trust, as stage 3 did its own.
- **Digest-checked, not authenticated (review R5 of stage 3, plan D11's one weakening):**
  the digest is a SHA-256 checksum anyone can recompute. A `/4` document whose records or
  state are altered and whose digest is recomputed over them is accepted when it is
  well-formed and consistent as above (pinned by
  `test_this_services_own_format_is_checked_by_its_digest_not_authenticated`); a stale
  digest, a wrong format, a record that is not text, a truncated body or an inconsistent
  state is `422` and changes nothing.
- **Earlier formats, `/1`, `/2`, `/3`:** replayed with every answer rendered and compared
  (equal text first, the projection on a difference: `"ecosystem": "plain"`,
  `"requires": []`, `"amended_day": null` and `"withdrawn_day": null` are what earlier
  stages never wrote), so an altered record under a recomputed digest is `422` for them;
  a repeat answers the text the earlier stage logged (DW32). The floor is the highest day
  the document accepted: a scan dated before it is `409 stale_time`, `as_of` and `known`
  before it `422` (DW33).

## Open limits

- `/3` takeover import at full volume (verified, as ruled): 11.3 s and 28.8 s against the
  10 s limit, on the host's quiet phase and a slow one. The Delivery Manager ruled this an
  open finding, not a blocker, while the path stays fully verified (ruling (b)).
- Restart is a trusted replay of the log: 10-23 s at full volume, under the 60 s limit, above
  the 20 s aimed at.
- Plans: stage 3's limits carry over (single moves of rule 4 swept to the end; at 1000
  slots on very wide fleets a plan can take over 1 s; `stage-3/lab/RESULTS.md`). 50 plans
  for 50 different days at once take 1.8-3.9 s (the residue of every stage: plans run one at
  a time under the lock).
- 50 reads at once of 15 different past days as known on different days, on the skewed
  shape: the slowest 1.2 s. Each such read works out its day once (then kept); a burst of
  many different days waits for them one by one. Single reads of the past stay under 0.3 s.
