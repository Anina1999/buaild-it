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

Rule 4 at full volume, in the image (`lab/rule4.py`; `--shape spread|wide`, `--seed`):

```sh
docker run --rm --network none --cpus 2 -v "$PWD":/stage -w /stage <image> python lab/rule4.py --shape wide
```

## Chosen policy

`planner.Regret(slack=6, lam=0.0)`, `cells=32`, `glance=3`, `budget=0.05` s, `nodes=200`,
`glimpse=0.2` s, `stop=0.3` s, `limit=0.8` s (the defaults in `app/planner.py`). Each group
(a windowed, unfrozen deployment and a package with a closable exposure) is ranked by an
estimate (its best single move among its newest 3 closing versions); when it reaches the top
of the heap its sets are searched (`bundles.complete`, each search for value stopped at 200
partial sets) and valued over the deployment's next unfrozen window plus 6 days, net of what
the new versions open. A set that opens a shared slot also counts what other deployments
gain by joining it free. Choosing by value ends at 0.3 s; then, while slots remain, rule
4's sweep adds every allowed single closing move, to the end whatever the clock (review
R1, cycle 3), then searches exactly for sets of several moves until 0.8 s.

The table below was played at commit 1925c11, whose sweep stopped single moves at 0.7 s and
sets at 0.5 s. The review fixes changed only rule 4's sweep: closing releases cached per
group, groups with no single move or no set not searched again while nothing changed for
them, set searches skipped when the first broken requirement cannot be mended, sets until
0.8 s (4f36229), and single moves with no deadline at all, checked by only the
requirements of and on the moved package (`bundles.broken_by`, which reports a broken
requirement exactly when `bundles.broken` does) (cycle 3). On these quarters no plan came
near 0.7 s (slowest call 0.314 s), so no deadline of the sweep was reached and the changes
alter only how fast it decides.

## Open limits (review of stage 3, rulings of the Delivery Manager)

- Rule 4 at volume (review R1). Single closing moves are swept to the end, whatever the
  clock, so no plan with slots left leaves one out; only the exact search for sets of
  several moves stops at 0.8 s. `lab/rule4.py` checks it in the image (python 3.12,
  `--cpus 2`, no network): it builds the full volume, imports the export into a fresh
  service and asks for the first plans after the import at `slots` 36, 100 and 1000, three
  times, the order turned so each is the very first once, then checks every unmoved group
  for an allowed single closing move that fits. At the commit of cycle 3 none was left out,
  on four states: `spread` seed 7 (3,141-3,448 groups) and seed 101 (3,370-3,727 groups;
  the state where review cycle 2 found 0 of 36 slots used on day 181, now 36), and `wide`
  (7,740 groups: every window open, nearly every pair exposed; the legal maximum is
  300 x 30 = 9,000 pairs). Plans at 36 and 100 slots answered in 0.38-1.38 s, at 1000
  slots in 0.69-1.40 s (`spread`) and 1.36-3.15 s (`wide`, 820 single moves in one plan).
  With every deadline passed (single moves alone) a plan took 0.20-0.98 s on `spread` and,
  at 1000 slots on `wide`, 3.02 s (one run). The same work varied up to threefold between
  runs on this host. So a plan can exceed 1 s when hundreds of slots are left for
  thousands of groups; rule 4 is kept over the latency there, by ruling. Exact searches for
  sets past 0.8 s stay best-effort at that volume. At the simulator's scale (`slots` at most
  36) every quarter in five lab runs passed rule 4.
- Import at volume (review R2). `POST /_test/import` of a synthetic 180-day full-volume
  export takes about 11 s (spread shape) and 25 s (skewed shape) in the image, against the
  10 s limit. Restart over the same states takes 12-24 s (limit 60 s).
- 50 concurrent plans for 50 different days at full volume take 2-3 s (the residue of
  stages 1 and 2).

## Import of this service's own documents: digest-checked, not authenticated

A document in this service's own format (`exposure-state/3`) is replayed on trust: its
digest over the base, the records (as their log text) and the floor is checked, and its
records are applied without being validated or answered again; a refusal only takes its
key. A `/3` document with a stale digest, a wrong format, an extra or missing member, a
record that is not text, a truncated body, or any other change that does not carry a digest
recomputed over it is `422` and changes nothing. The digest is a SHA-256 checksum that
anyone can recompute, not a signature: it shows the document is whole, not who produced
it. So a `/3` document whose records or statuses are altered *and* whose digest is
recomputed over them is accepted and changes the state (review R5; the one weakening
against plan D11, pinned by
`test_this_services_own_format_is_checked_by_its_digest_not_authenticated`). A document of
an earlier stage (`exposure-state/1` or `/2`) is replayed and every answer compared, so
the same alteration there is `422`. Restart replays the service's own log the same way as
a `/3` document.

## Held-out quarters (not used for tuning)

| seed | size, profile | start_loss (baseline) | loss (chosen) | score | broke |
|---|---|---|---|---|---|
| 101 | default | 214369797 | 83813556 | 60.9 | |
| 102 | default | 335660615 | 68784376 | 79.5 | |
| 103 | default | 170150028 | 46890164 | 72.4 | |
| 104 | default | 154359368 | 59112284 | 61.7 | |
| 105 | default | 450274301 | 89054797 | 80.2 | |
| 106 | default | 232035062 | 82864094 | 64.3 | |
| 101 | default shared | 307058522 | 83830715 | 72.7 | |
| 102 | default shared | 448422297 | 62012831 | 86.2 | |
| 103 | default shared | 266411048 | 42791277 | 83.9 | |
| 101 | default staggered | 300307732 | 88298337 | 70.6 | |
| 102 | default staggered | 454678755 | 69692059 | 84.7 | |
| 103 | default staggered | 261333393 | 47741015 | 81.7 | |
| 201 | largest | 1113503579 | 296762570 | 73.3 | |
| 202 | largest shared | 1473537031 | 380796745 | 74.2 | |

Mean score 69.8 (6 standard), 80.9 (3 shared), 79.0 (3 staggered), 73.3 and 74.2 (largest).
Every quarter passed `audit` for both policies; on no quarter is the chosen policy's loss
above the baseline's. Acceptance of plan U7 holds. The slowest call of the chosen policy in
process was 0.314 s (three quarters played in parallel).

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

## What the earlier held-out runs found, and what changed

The same seeds were played five times: the first three runs each found something; the
fourth and fifth passed, the fifth (on the final code, where nothing in the value phase
searches after its deadline) is the table above.
- Third run: seed 202 (largest shared) broke rule 4 on day 179: the sweep spent its time
  on exact set searches before single moves. The sweep now adds every single move first.
- Between runs the full-size load check (U8) made plans cheaper and bounded: estimates look
  at 3 versions for at most 0.2 s, value until 0.3 s, sets until 0.5 s, single moves until
  0.7 s.

The first held-out run used a planner whose plans answered by 0.6 s.
- Seed 201 (largest) broke rule 4 on day 131: the deadline cut a plan before its rule-4
  sweep while a single upgrade would have closed an exposure. The planner now stops
  choosing by value at 0.45 s and always runs the sweep, single moves first.
- On `world_2` quarters it lost to stage 2 (50.9 / 56.2 / 60.7 / 54.7): it valued a shared
  slot by one deployment's gain. A set opening a shared slot now counts the others' too.
- Before that, plans at the largest size took up to 118 s: a search for a set that does
  not exist is exhaustive. Searches for value now stop at 200 partial sets and reuse their
  answers; only rule 4's sweep searches to the end.
