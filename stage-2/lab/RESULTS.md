# Lab results, stage 2 — the planner against stage 2's starting policy

Plan unit U6. Each row plays one seeded quarter of the kickoff's `world_2.make_quarter` (four
ecosystems, versions written several ways, yanks, freezes, halved slots) against the service
in process (`lab/inprocess.py`, no sockets, fsync skipped), ends with `world_2.audit`, and
scores with the judges' own `held.quarter_score(loss, start_loss)`. `start_loss` is the same
quarter played with `planner.baseline`, stage 2's starting policy read literally (plan D10):
the whole list walked, the oldest live closing version that keeps the plan within `slots`
slots. The held quarters' key is not in the stage material, so these seeds stand in for it.

## How to run

From `stage-2/`, with the kickoff's virtualenv (`world_1`, which `world_2` imports, needs httpx):

```sh
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-108 --control
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 201-202 --size largest
python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 1-6 --try slack=4,lam=0
```

## Chosen policy

`planner.Regret(slack=6, lam=0.0)`, `cells=32`, `budget=0.05` s (the defaults in
`app/planner.py`, `POLICY`). Each candidate (deployment, package) values its newest distinct
live closing versions by the weighted loss the upgrade saves before the deployment's next
unfrozen window plus 6 days, net of exposures the version would open. Slots then go best
first: a `plain` group alone, or a version of another ecosystem's package together with every
uncovered deployment it helps, in one slot (plan D9). The loop stops only when every group is
upgraded or the slots are spent (rule 4).

## Held-out quarters (not used for tuning)

| seed | size | start_loss (baseline) | loss (chosen) | score | broke |
|---|---|---|---|---|---|
| 101 | default | 53325461 | 22479141 | 57.8 | |
| 102 | default | 53676761 | 20277075 | 62.2 | |
| 103 | default | 53979363 | 18975301 | 64.8 | |
| 104 | default | 50462466 | 18969880 | 62.4 | |
| 105 | default | 50533298 | 22737867 | 55.0 | |
| 106 | default | 47415174 | 17977512 | 62.1 | |
| 107 | default | 61849799 | 21611402 | 65.1 | |
| 108 | default | 48025805 | 21775139 | 54.7 | |
| 201 | largest | 261110927 | 78412250 | 70.0 | |
| 202 | largest | 218162986 | 66704622 | 69.4 | |

Mean score 60.5 over the 8 default quarters (worst 54.7), 69.7 over the 2 largest; every
quarter passed `audit` for both policies; on no quarter is the chosen policy's loss above the
baseline's. Acceptance of plan D14/U6 holds.

## What slot sharing buys (control)

The control plays the chosen valuation but counts every upgrade as a slot of its own (the
stage-1 way, `lab/run_lab.py --control`). On all 8 default held-out quarters it **breaks rule
4** within the first three days (`WorldError: … 17 of 18 slots used while … would close …`):
when two of its upgrades share a slot the plan uses fewer slots than it believes, and a
closable group is left out. So counting slots as stage 2 does is a correctness requirement
here, not only a gain: the control scores 0 on every one of these quarters.

## Tuning (seeds 1–6, default size)

Mean score over the six quarters, every quarter audited:

| setting | mean score |
|---|---|
| slack=0, lam=0 | 57.4 |
| slack=2, lam=0 | 60.8 |
| slack=4, lam=0 | 61.3 |
| **slack=6, lam=0** | **61.5** |
| slack=6, lam=0.5 | 61.4 |
| slack=8, lam=0 | 61.3 |
| slack=12, lam=0 | 60.9 |

As in stage 1, slack 4–8 is a plateau and the exploit likelihood adds nothing; the stage-1
defaults were kept.
