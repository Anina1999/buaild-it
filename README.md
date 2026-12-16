# BuAIld it — Dark Factory Hackathon entry

Track: **exposure** (Starfield Labs buildathon, band-ai/starfield-buildathon-2026).
Team: BuAIld it. The code under `stage-N/` was written by a band of five agent seats in one Band Desktop room; no human wrote or committed code there.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, settings, how work flows, how bad work is caught, measured time and cost, how to reproduce it |
| `mandates/` | One mandate per seat, named after the seat; each starts with its harness, model and effort |
| `room.json` | The room, downloaded unchanged from Band (Download full session) |
| `usage.json` | Tokens per model for the Claude Code seats, from `python -m harness usage` |
| `stage-1/` … `stage-4/` | One complete, buildable service per stage reached, each with its `Dockerfile` and `RUN.md` |

To check a stage: `python -m harness run --track exposure --repo . --stage N --mode isolated` from a kickoff checkout.
