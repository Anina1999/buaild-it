# BuAIld it — Dark Factory Hackathon entry

Track: **exposure** (Starfield Labs buildathon, band-ai/starfield-buildathon-2026).
Team: BuAIld it. The code under `stage-N/` was written by a band of five agent seats in one Band Desktop room; no human wrote or committed code there.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, settings, how work flows, how bad work is caught, measured time and cost, how to reproduce it |
| `mandates/` | One mandate per seat, named after the seat; each starts with its harness, model and effort |
| `room.json` | The room, downloaded unchanged from Band Desktop (Download full room transcript) |
| `usage.json` | Tokens per model for the three Claude Code seats, from `python -m harness usage`; the two OpenCode seats are measured in `FACTORY.md` |
| `stage-1/` … `stage-3/` | One complete, buildable service per stage reached, each with its `Dockerfile`, `RUN.md`, plan and tests |
| branch `exposure-stage-4` | Stage 4 as the band left it: built, but not merged, because Band's API went down during its final code review |

## Result

Stages 1–3 of the exposure track, merged on `main` by the Delivery Manager after plan review, code review and an isolated harness run. From the task to the third merge: 21 h 46 min; total cost about $227 (Claude API-equivalent plus DeepSeek billed). The run, its cost and the defects review caught are in `FACTORY.md`.

To check a stage: `python -m harness run --track exposure --repo . --stage N --mode isolated` from a kickoff checkout.
