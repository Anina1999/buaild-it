# Lab results — the planner against spec §14's starting policy

Plan unit U7. Each row plays one seeded quarter of the kickoff's `world_1.make_quarter` against
the service in process (`lab/inprocess.py`, no sockets, fsync skipped), ends with
`world_1.audit`, and scores with the judges' own `held.quarter_score(loss, start_loss)`.
`start_loss` is the same quarter played with `planner.baseline`, spec §14 read literally.
The held quarters' key is not in the stage material, so these seeds stand in for it.

## How to run

From `stage-1/`, with the kickoff's virtualenv (it has `httpx`, which `world_1` imports):

```sh
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-108
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 201-202 --size largest
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 1-6 --grid
```

## Chosen policy

`planner.Regret(slack=6, lam=0.0)` (the defaults in `app/planner.py`, `POLICY`), with
`cells=32` and `budget=0.05` s. The plan started the budget at 0.4 s; the full-size load
check (U8) and review finding R1 lowered it, and the per-plan cost tables were added: a
skewed full-size state took 0.67 s per plan at 0.4 and about 0.1–0.15 s now (in process).
Plans of the generator's quarters take under 0.05 s, and the losses below were re-checked
unchanged after each of these changes (seeds 101, 104, 108, 201).
Each candidate (deployment, package) gets the version whose upgrade saves the most
weighted loss over the days until the deployment's next window plus 6, net of any
exposure the new version would open; groups are taken best first.
`lam=0` means an unflagged advisory's `likelihood` is not used.

## Held-out quarters (not used for tuning)

| seed | size | start_loss (§14) | loss (chosen) | score | broke |
|---|---|---|---|---|---|
| 101 | default | 60511049 | 33045213 | 45.4 | |
| 102 | default | 78840320 | 39164991 | 50.3 | |
| 103 | default | 66558863 | 32204825 | 51.6 | |
| 104 | default | 58242202 | 32345481 | 44.5 | |
| 105 | default | 50777632 | 24691585 | 51.4 | |
| 106 | default | 64641994 | 34371527 | 46.8 | |
| 107 | default | 62466235 | 29444390 | 52.9 | |
| 108 | default | 89762033 | 35579964 | 60.4 | |
| 201 | largest | 238200784 | 93790203 | 60.6 | |
| 202 | largest | 276280059 | 100916929 | 63.5 | |

Mean score 50.4 over the 8 default quarters, 62.0 over the 2 largest; every quarter passed
`audit` for both policies; on no quarter is the chosen policy's loss above the baseline's.
Acceptance of plan U7 (mean > 0, no losing seed) holds.

## Tuning (seeds 1–6, default size)

Mean score over the six quarters, every quarter audited:

| slack | lam=0 | lam=0.25 | lam=0.5 | lam=1 | lam=2 |
|---|---|---|---|---|---|
| 0 | 46.2 | | 45.5 | 44.7 | 43.3 |
| 1 | 51.5 | | 50.8 | 50.2 | 49.2 |
| 2 | 53.3 | | 53.0 | 52.2 | 51.1 |
| 4 | 54.6 | | 54.4 | 53.7 | 52.4 |
| 6 | **54.8** | | | | |
| 8 | 54.5 | 54.8 | | | |
| 12 | 54.1 | | | | |
| 20 | 53.4 | | | | |
| 30 | 52.2 | | | | |

slack 4–8 is a plateau; 6 was taken from its middle. A larger `lam` lowered the score at
every slack, so the exploit likelihood is left out (`lam=0`).

## Tried and dropped

- Lowering an unflagged advisory's likelihood by the days it has gone unexploited
  (`p·s/(1−p+p·s)`, `s = exp(−age/delay)`): 54.0 (`slack=8, lam=1, delay=10`) and 53.2
  (`slack=8, lam=2, delay=5`), both below `lam=0`. Removed from the code.
- Leftover slots on non-closing upgrades (plan D14, optional, default off): not tried.
