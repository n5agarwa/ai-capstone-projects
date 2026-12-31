# API Incident Ops Lab

A local incident management and API reliability lab. Track service incidents and run synthetic workloads to see how throttling, retries, and recovery affect real measured results.

## Watch the demo

[![Completed workload comparison in the Reliability lab](docs/media/recovery-comparison.png)](docs/media/throttling-recovery.mp4)

[Watch the 35-second screen recording with English captions](docs/media/throttling-recovery.mp4). Each mode sends 100 synthetic requests against an upstream capacity of 20 per four seconds. In the recorded run, naive processing completed 20 requests. Resilient processing completed all 100 with zero duplicate downstream operations, and the linked incident moved to Mitigated.

![Reliability dashboard during an HTTP 429 cooldown with queued jobs and an investigating incident](docs/media/throttling.png)

[Incident dashboard screenshot](docs/media/incident-dashboard.png) · [Mitigation timeline screenshot](docs/media/incident-timeline.png)

## Architecture

```mermaid
flowchart TB
    client["Browser or REST client"]
    subgraph app["Single FastAPI process"]
        api["Jinja dashboard and JSON API"]
        worker["Async recovery worker<br/>Rate budget, retries, cooldown, circuit breaker"]
        mock["Synthetic upstream<br/>Per-run rate limit and idempotent replay"]
        monitor["Incident monitor"]
    end
    db[("SQLite<br/>Jobs, attempts, receipts, incident history")]

    client -->|Controls and queries| api
    api -->|Enqueue jobs and read metrics| db
    worker -->|Claim jobs and record attempts| db
    worker -->|HTTPX requests| mock
    mock -->|HTTP status and Retry-After| worker
    mock -->|Persist or replay results| db
    monitor -->|Read signals and audit recovery| db
```

The API and UI read the same persisted state. The worker leases jobs before sending them and stores results after the call. The monitor turns observed failure conditions and recovery evidence into incident history. See [ARCHITECTURE.md](docs/ARCHITECTURE.md) for the data model and [RELIABILITY.md](docs/RELIABILITY.md) for the delivery guarantees and single-process limits.

## Run locally

From the `api-incident-ops-lab` folder with Python 3.11 or newer:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.

Open the [dashboard](http://127.0.0.1:8000/) and choose **New incident**. Use the incident table to search, filter, sort, or edit. Open any incident to view its timeline and status history, and use **Update status** to progress or reopen it. The dashboard totals cover the workspace. Filters narrow the incident table.

The service creates `data/incident-reliability.sqlite3` on startup and upgrades existing Phase 1 and Phase 2 files in place. Set `INCIDENT_DATABASE_PATH` to use a different file. Relative paths are resolved from the working directory. Run one Uvicorn process bound to loopback. This local lab has no user sign-in and uses locally bundled Bootstrap CSS.

## Run the reliability demo

1. Open the [Reliability lab](http://127.0.0.1:8000/reliability) and select **Naive vs. resilient**. Leave the workload at 100 requests per run and the upstream budget at 20 requests per five seconds.
2. Choose **Start simulation**. The page polls for request states, cooldown, circuit state, and measured comparison results. Each run has an independent upstream rate window.
3. Open a request to see its attempt history and correlation ID. Open a linked incident to see detection and mitigation events. JSON trace logs are written to the Uvicorn console.
4. Try pausing processing, restarting Uvicorn with the same database, and resuming from the dashboard. Pending jobs and pause settings survive. Work interrupted during processing becomes eligible again after its lease expires.

To clear synthetic runs, pause processing and wait for in-flight jobs to finish or their leases to expire. Type `RESET` in the dashboard confirmation field. Existing incident records and their audit history are retained.

## Explore workload history

Start a comparison in the Reliability lab, then open [History](http://127.0.0.1:8000/history). Compare outcomes and p50, p95 and p99 attempt latency across runs. Select a run ID for its backlog timeline. Refresh to include new activity.

To produce two dead letters locally with processing enabled, exhaust the retry budget on a simulated server error.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/simulations \
  -H 'Content-Type: application/json' \
  -d '{"mode":"resilient","request_count":2,"config":{"fault":"server_error","fault_every":1,"max_attempts":1}}'
```

Filter by the returned run ID and error `server_error`, then open a job trace. History follows the configured SQLite file across restarts. Reset clears managed workload history. See [metrics and filters](docs/API.md#workload-history).

## Verify the wheel and replay the demo

From `api-incident-ops-lab` on Linux with Python 3.11+ and Bash, run
`bash scripts/verify_wheel.sh`. The separate Chromium CI job passes
`--with-deps` to install browser system libraries. For an existing browser,
use `CHROMIUM_PATH=/usr/bin/chromium bash scripts/verify_wheel.sh`.

The script builds one wheel, installs it and Playwright in a fresh virtual
environment, then starts Uvicorn from a temporary directory with isolated
Python imports. It checks readiness, bundled assets, incident validation and
creation, three successful requests per mode, and two terminal server errors.
It checks filtered history and a request trace before and after restarting
with the same SQLite file. The temporary environment and data are removed on exit.

For a manual demo, build from the same directory and keep the server running
while following [Run the reliability demo](#run-the-reliability-demo) and
[Explore workload history](#explore-workload-history) above.

```bash
demo=$(mktemp -d)
python -m pip wheel --no-deps --wheel-dir "$demo" .
cd "$demo"
python -m venv env
env/bin/python -I -m pip install ./*.whl
export INCIDENT_DATABASE_PATH="$demo/demo.sqlite3"
env/bin/python -I -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Stop with Ctrl+C and repeat the last command to confirm history persists.

## Load sample incidents

Run this optional helper from the source checkout in `api-incident-ops-lab`
with project dependencies installed. The wheel excludes the `scripts` directory.

```bash
python -m scripts.seed_demo
```

This opt-in command adds six synthetic incidents to the configured database each time it runs. Set `INCIDENT_DATABASE_PATH` to a separate file to keep sample records isolated. Application startup creates or upgrades the schema and leaves seeding to the command.

## Try the API

```bash
curl -X POST http://127.0.0.1:8000/api/incidents \
  -H 'Content-Type: application/json' \
  -d '{"title":"Inventory requests timing out","description":"Synthetic requests exceeded their deadline.","severity":"high","affected_service":"inventory-api"}'
curl 'http://127.0.0.1:8000/api/incidents?severity=high&page_size=5'
```

The [OpenAPI schema](http://127.0.0.1:8000/openapi.json), [liveness](http://127.0.0.1:8000/health), and [readiness](http://127.0.0.1:8000/ready) remain available. See [API.md](docs/API.md) for edit, resolve, reopen, and delete examples.

## Tests and CI

Activate the virtual environment and install the development dependencies from the setup above, then run:

```bash
python -m pytest -q -W error
python -m ruff check .
python -m ruff format --check .
```

Verified locally on Python 3.12.14 with **45 passing tests**, clean lint, and clean formatting. Tests use temporary SQLite databases and an in-process synthetic upstream. The [CI workflow](../.github/workflows/ci.yml) runs the same commands on Python 3.11 and 3.13 for pull requests to `main` and pushes to `main`.

## Development roadmap

Phases 1–4 are implemented: FastAPI and SQLite foundations, incident CRUD with an audit trail, the durable simulation and recovery engine, and historical monitoring.

| Next milestone | Completion criteria |
| --- | --- |
| **Phase 5 — Release verification** | Installed-wheel Chromium smoke job and demo instructions added. Tagged release and publication await human approval. |

See the [incident runbook](docs/INCIDENT_RUNBOOK.md) and [test coverage](docs/TESTING.md).
