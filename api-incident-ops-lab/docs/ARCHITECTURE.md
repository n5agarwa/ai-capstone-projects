# Architecture

The project uses one local FastAPI process and one file-backed SQLite database. The JSON API and Jinja dashboard call the same incident service, which applies lifecycle rules and uses SQLAlchemy repositories for storage.

```text
app/
  api/           FastAPI routes and dependencies
  core/          Application configuration
  models/        SQLAlchemy mappings and constraints
  schemas/       Pydantic API types
  services/      Incident workflows, recovery worker, retry, circuit, and metrics
  repositories/  SQLite lifecycle, schema upgrades, queries, and durable queue
  simulators/    Local synthetic upstream and sliding-window rate limiter
  web/           Browser routes and Jinja configuration
  templates/     Incident dashboard, forms, and detail pages
  static/        Dashboard styles and bundled Bootstrap CSS
tests/           HTTP and persistence verification
docs/            Architecture, endpoint contract, and testing guide
scripts/         Opt-in synthetic incident generator
```

## Data model

| Table | Purpose and relationships |
| --- | --- |
| `incidents` | Incident details, lifecycle state, UTC timestamps, assignment, and an optional simulation run. A deletion timestamp removes the record from active views. |
| `incident_events` | Creation and edit events plus the original Phase 1 timeline. Each references one incident. |
| `incident_history` | One row per status change with the previous and new statuses, reason, UTC timestamp, and incident foreign key. |
| `simulation_runs` | Mode, immutable synthetic configuration, comparison group, run timing, cooldown, and circuit state. |
| `api_requests` | One logical job per run/key and run/request UUID. Stores synthetic metadata, queue state, attempt budget, timestamps, lease, and correlation ID. The legacy status remains a projection of the new worker state. |
| `request_attempts` | One row per claim. Records the result, latency, cooldown instruction, scheduled delay, circuit state, and downstream replay signal. |
| `mock_receipts` | Successful synthetic downstream results, keyed by scope and idempotency key, with a unique request UUID per scope. |
| `processing_control` | Persistent pause flag and shared worker concurrency and rate settings. |
| `recovery_alerts` | A unique run and condition links detection and recovery times to an incident and its audit timeline. |

The persisted incident statuses are `open`, `investigating`, `mitigated`, and `resolved`. Severity values are `critical`, `high`, `medium`, and `low`. A resolved row requires a resolution and a resolution timestamp. Times are normalized to UTC on write and returned as timezone-aware values. The attempt table stores metadata only.

Each SQLite connection enables foreign keys using a connection hook. [SQLAlchemy SQLite documentation](https://docs.sqlalchemy.org/en/20/dialects/sqlite.html#foreign-key-support)

## Incident flow

FastAPI opens the database during startup and releases connections on shutdown. `/health` answers without accessing storage. `/ready` verifies that the expected tables and columns are readable.

The REST endpoints and browser forms validate inputs against the same Pydantic constraints. The service accepts `open` → `investigating` → `mitigated` → `resolved` → `open`. A status change requires a reason and resolving requires notes. Reopening clears the active resolution timestamp and preserves the existing notes and history. Status changes and their history rows commit together. Incident edits and creation events also commit together. SQLite write transactions take their lock before reading the current state so concurrent updates validate against the current record.

The dashboard reads workspace totals and the filtered list from the same SQLite snapshot. Metrics count visible incident records directly. Detail pages combine general events and status history into one timeline and show the structured transition history separately.

## Storage upgrade

Phase 1 databases have `PRAGMA user_version = 0`. The first upgrade adds incident fields and history and sets the version to `1`. Phase 3 adds queue, circuit, and timing fields and supporting tables, then sets the version to `2`. Both upgrade steps use SQLite transactions. Existing records retain their IDs, statuses, times, links, and timeline events. Previously recorded simulation rows are marked unmanaged and are skipped by the worker and synthetic reset. Legacy incidents without a service use `Unspecified`.

## Simulation and recovery

1. The API commits a run and its workload together. A comparison creates two runs with the same settings and operation mix and separate upstream rate windows.
2. The scheduler admits resilient work with bounded concurrency and a shared sliding outbound budget. The queue claims work in a short `BEGIN IMMEDIATE` transaction using a conditional update, a lease token, and a new attempt row. Naive jobs get one attempt with a separate local safety cap of 24 in-flight calls.
3. HTTPX sends the synthetic request to the mock through an in-process ASGI transport. An injected clock enforces the deadline. The mock persists successful results before introducing response latency and replays the saved result for a matching duplicate. [HTTPX transport documentation](https://www.python-httpx.org/advanced/transports/#asgi-transport)
4. The worker records the outcome against its lease and either finishes the job or schedules the next eligible time. A 429 sets the run cooldown. Availability failures feed the separate circuit breaker. Outbound work happens outside the queue transaction.
5. A monitor reads queue depth, recent errors, throttling, and the circuit. It records one incident per condition per run and uses the existing incident lifecycle when sufficient recovery evidence is present. The dashboard polls the API's persisted metrics and the request trace shows every attempt.

## Tradeoffs and technical debt

- SQLite reduces setup and makes the demo portable. Conditional claims and leases protect a single job, while the runtime rate budgets cover a single application process. See [RELIABILITY.md](RELIABILITY.md) for delivery and concurrency limits.
- The startup migration supports fresh databases and the known Phase 1 and Phase 2 schemas. Later schema changes need a new migration step and preservation tests.
- Soft deletion preserves audit rows and ID references. A retention or data purge policy would need separate rules if the lab ever handled real data.
- The in-process upstream exercises HTTP status, headers, and deadlines without external network calls. Real networks introduce failure modes beyond this simulator's coverage.
- Separate request, attempt, and receipt rows preserve the distinction between user-visible outcomes, retry overhead, and downstream operations.

## Phase 4 history

The HTML and JSON routes share a read service and a single SQLite read transaction per request. Two paged queries fetch managed runs and dead letters with one extra row to detect continuation. Grouped job counts and SQLite window functions compute exact attempt percentiles for the displayed run IDs. One conditional aggregation reconstructs the first run's backlog from job lifetimes. Query count and response size are bounded. Sorting cost still grows with attempts in those runs, and selective filters may scan older records.

Schema version 2 is unchanged. History needs no sampler, backfill or additional writes. Existing managed runs are immediately visible, unmanaged rows remain untouched, and the existing simulation reset controls retention.
