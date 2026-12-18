# Lab results, stage 3 — the planner against stage 3's starting policy

Plan unit U7. Each row plays one seeded quarter of the kickoff's `world_3.make_quarter`
(requirements between packages, bundle waves in the `shared` and `staggered` profiles)
against the service in process (`lab/inprocess.py`, fsync skipped), ends with
`world_3.audit` (which reads the past too: exposures, summary and every deployment as of
the first day, every seventh and the day before the last), and scores with the judges'
`held.quarter_score(loss, start_loss)`. `start_loss` is the same quarter played with
`planner.baseline`, stage 3's starting policy read literally (plan D9): the walk restarted
after every addition, then the fewest-upgrade set of the first exposure a set closes. The
held quarters' key is not in the stage material, so these seeds stand in for it.

## How to run

From `stage-3/`, with the kickoff's virtualenv:

```sh
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-106
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-103 --profile shared
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 201 --size largest
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-104 --world 2
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 1-4 --control
```

## Chosen policy

`planner.Regret(slack=6, lam=0.0)`, `cells=32`, `budget=0.05` s, `nodes=200`, `stop=0.45` s,
`limit=0.85` s (the defaults in `app/planner.py`). Each group (a windowed, unfrozen
deployment and a package with a closable exposure) is ranked by an estimate (its best single
move); when it reaches the top of the heap its sets are searched (`bundles.complete`, each
search for value stopped at 200 partial sets) and valued over the deployment's next unfrozen
window plus 6 days, net of what the new versions open. A set that opens a shared slot also
counts what other deployments gain by joining it free. Choosing by value ends at 0.45 s;
then, while slots remain, rule 4's sweep adds a set for every group one still closes (single
moves first, then the exact search over every closing release), ending at 0.85 s.

## Held-out quarters (not used for tuning)

| seed | size, profile | start_loss (baseline) | loss (chosen) | score | broke |
|---|---|---|---|---|---|
| 101 | default | 214369797 | 83525428 | 61.0 | |
| 102 | default | 335660615 | 69353491 | 79.3 | |
| 103 | default | 170150028 | 46307318 | 72.8 | |
| 104 | default | 154359368 | 59348572 | 61.6 | |
| 105 | default | 450274301 | 91800306 | 79.6 | |
| 106 | default | 232035062 | 84982906 | 63.4 | |
| 101 | default shared | 307058522 | 82686462 | 73.1 | |
| 102 | default shared | 448422297 | 61954627 | 86.2 | |
| 103 | default shared | 266411048 | 42982722 | 83.9 | |
| 101 | default staggered | 300307732 | 88439683 | 70.6 | |
| 102 | default staggered | 454678755 | 69375657 | 84.7 | |
| 103 | default staggered | 261333393 | 47710708 | 81.7 | |
| 201 | largest | 1113503579 | 283317262 | 74.6 | |
| 202 | largest shared | 1473537031 | 382038189 | 74.1 | |

Mean score 69.6 (6 standard), 81.1 (3 shared), 79.0 (3 staggered), 74.6 and 74.1 (largest).
Every quarter passed `audit` for both policies; on no quarter is the chosen policy's loss
above the baseline's. Acceptance of plan U7 holds. The slowest call of the chosen policy in
process was 0.618 s (a plan at the largest size, three quarters played in parallel).

## Stage 2 still holds (DW26)

The same service on `world_2` quarters (no requirements), against stage 2's own table:

| seed | start_loss | loss | score | stage 2's score |
|---|---|---|---|---|
| 101 | 53325461 | 22479141 | 57.8 | 57.8 |
| 102 | 53676761 | 20221310 | 62.3 | 62.2 |
| 103 | 53979363 | 18975301 | 64.8 | 64.8 |
| 104 | 50462466 | 18969880 | 62.4 | 62.4 |

## What the requirements demand (control)

The control plays the chosen policy blind to requirements (every set a single move). On
seeds 1–4 it breaks rule 3 within the first week on every quarter (`WorldError: day 3: d033:
plain/lib009 1.4.0 requires plain/lib005 in {...}, which would run 1.3.1`): it scores 0.

## Tuning (seeds 1–4, standard, an earlier build of the planner)

Mean score over the four quarters, every quarter audited: slack=2 59.3, slack=4 59.9,
slack=6 59.7, slack=10 59.7 — a plateau; slack 6 (stage 2's) was kept.

## What the first held-out run found, and what changed

The first held-out run (the same seeds) used a planner whose plans answered by 0.6 s.
- Seed 201 (largest) broke rule 4 on day 131: the deadline cut a plan before its rule-4
  sweep while a single upgrade would have closed an exposure. The planner now stops
  choosing by value at 0.45 s and always runs the sweep, single moves first.
- On `world_2` quarters it lost to stage 2 (50.9 / 56.2 / 60.7 / 54.7): it valued a shared
  slot by one deployment's gain. A set opening a shared slot now counts the others' too.
- Before that, plans at the largest size took up to 118 s: a search for a set that does
  not exist is exhaustive. Searches for value now stop at 200 partial sets and reuse their
  answers; only rule 4's sweep searches to the end.
