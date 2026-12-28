# Testing

From the `api-incident-ops-lab` folder, install the development dependencies and run:

```bash
python -m pip install -e '.[dev]'
python -m pytest -q -W error
python -m ruff check .
python -m ruff format --check .
```

The suite uses temporary SQLite files and real SQLAlchemy transactions. It covers startup, liveness and readiness, incident CRUD and persistence after restart, UTC date filters, literal search, stable pagination, validation and error responses, the lifecycle including reopening, audit rollback, concurrent status submissions, Phase 1 data migration, demo data, and dashboard rendering and form submissions. Tests make no third-party network requests.

The HTTP tests enter the app's lifespan explicitly and send requests with HTTPX's in-process ASGI transport. [FastAPI async testing guide](https://fastapi.tiangolo.com/advanced/async-tests/)

## Verification and CI

The three commands were run locally with Python 3.12.14. Pytest reported 45 passing tests, Ruff reported clean lint, and all 62 Python files checked by Ruff were formatted. The [GitHub Actions workflow](../../.github/workflows/ci.yml) installs the development dependencies and repeats these checks inside the project folder on Python 3.11 and 3.13 for pull requests and pushes targeting `main`.

## Browser check

1. Start the app using [README.md](../README.md) and open `http://127.0.0.1:8000/`.
2. Open **New incident**, submit a synthetic incident, and confirm it appears in the list and in `GET /api/incidents/{id}`.
3. Search for its title, apply a severity or service filter, and edit its severity.
4. Advance the incident through investigation, mitigation, and resolution. Supply a reason for each transition and add resolution notes.
5. Reopen the incident and confirm that four transitions appear in the status history.
6. Shrink the browser width and check that the filters wrap and the incident table scrolls within its panel.

## Reliability scenarios

- The mock tests exercise success, rate windows, expiry, Retry-After, deterministic errors, and persisted replay.
- Queue tests cover idempotency, backpressure, conditional claims from concurrent threads, reconnect and lease expiry, cooldown, jitter, permanent failures, and dead-letter transitions.
- Worker tests inject a virtual clock. They exercise shared concurrency and rate limits, pause/resume, circuit probes, a downstream commit followed by client timeout, automatic detection and lifecycle updates, reset safety, and a real 100-request comparison through local ASGI routing.
- Migration tests verify old incident timelines, stored Phase 2 simulation rows, and the schema version guard.

Run just the accelerated comparison with `python -m pytest -q tests/test_recovery.py::test_full_virtual_workload_metrics_and_automated_incidents`. It advances an injected clock and uses real SQLite transactions and the in-process mock. No third-party network access or production data is required.

For a live smoke check, pause the worker, start a comparison, restart Uvicorn with the same database, and resume. Follow the selected run through a 429, check its linked incident and request trace, and compare dashboard totals with `/api/v1/metrics?run_id=ID`.

## Historical monitoring

The suite checks nearest ranks with 20 known durations, backlog boundaries, unfinished and expired attempts, timeout replay, zero durations, filtering, independent pages, trace links, restart, reset and exclusion of migrated unmanaged runs.

For a local smoke test, start Uvicorn with a fresh `INCIDENT_DATABASE_PATH`. Start a four-request comparison through the form, then run the [fault example](../README.md#explore-workload-history). Wait for completion. Compare the three runs at `/api/v1/history` with History. Filter to resilient and `server_error`, check that the fault run has two dead letters and zero final backlog, then follow a job link to its attempts. Exact durations and comparison outcomes depend on machine load.
