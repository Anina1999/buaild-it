# Running Exposure, stage 4

From this folder (`stage-4/`), build the image and start it:

```sh
docker build -t exposure-stage-4 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-4
```

The service answers `GET http://localhost:8080/health` with `200` once it is ready, and serves
the operations dashboard at `http://localhost:8080/dashboard` (open it with the ops token).
Nothing else is needed: no environment file, no volume, no network access at run time.

- `PORT` — the port the service listens on inside the container (default `8080`).
- `DATA_DIR` — where the state is kept (default `/var/lib/exposure`, inside the container).
  State survives a restart of the same container, including `docker restart --signal KILL`.
- `POST /_test/import` takes this service's own export and a stage-1, stage-2 or stage-3 service's export.

## Tests

Standard library only, from this folder:

```sh
python -m unittest discover -s tests -t .
```

The dashboard check drives a real browser and needs Playwright with its Chromium:

```sh
python tests/browser/check_dashboard.py
```

The lab (`lab/`) compares the planner with the stage's starting policy on simulated quarters
(`lab/RESULTS.md`), checks the takeover of an earlier stage's service (`lab/takeover.py`), and
loads the service at full size (`lab/load.py`).
