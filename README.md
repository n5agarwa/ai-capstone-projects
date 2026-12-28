# API Incident Ops Lab

A local incident management and API reliability lab. Track service incidents and run synthetic workloads to see how throttling, retries, and recovery affect real measured results.

## Run locally

From the repository root with Python 3.11 or newer:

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

## Load sample incidents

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

## Project status

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Service, SQLite schema, health checks, foundation tests | Implemented |
| 2 | Incident CRUD, lifecycle history, browser dashboard, and demo data | Implemented |
| 3 | Synthetic upstream, persistent queue, retries, circuit breaker, incident automation, and comparison | Implemented |
| 4 | Incident recovery, monitoring, and troubleshooting UI | Planned |
| 5 | End-to-end verification and portfolio walkthrough | Planned |

See the [architecture](docs/ARCHITECTURE.md), [reliability design](docs/RELIABILITY.md), [incident runbook](docs/INCIDENT_RUNBOOK.md), and [test instructions](docs/TESTING.md).
