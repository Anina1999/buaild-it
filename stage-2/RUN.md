# Running Exposure, stage 1

From this folder (`stage-1/`), build the image and start it:

```sh
docker build -t exposure-stage-1 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-1
```

The service answers `GET http://localhost:8080/health` with `200` once it is ready. Nothing
else is needed: no environment file, no volume, no network access at run time.

- `PORT` — the port the service listens on inside the container (default `8080`).
- `DATA_DIR` — where the state is kept (default `/var/lib/exposure`, inside the container).
  State survives a restart of the same container, including `docker restart --signal KILL`.

## Tests

Standard library only, from this folder:

```sh
python -m unittest discover -s tests -t .
```

The lab (`lab/`) compares the planner with the spec's starting policy on simulated
quarters; see `lab/RESULTS.md` for how to run it and what it found.
