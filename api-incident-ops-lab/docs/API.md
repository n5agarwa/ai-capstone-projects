# Incident API

## Available endpoints

| Method and path | Response |
| --- | --- |
| `GET /health` | `200` with `{"status":"ok"}` when the FastAPI process accepts requests. |
| `GET /ready` | `200` with `{"status":"ready"}` when the schema is readable, or `503` with `{"status":"unavailable"}` for a database error. |
| `GET /openapi.json` | Machine-readable OpenAPI schema. |
| `POST /api/incidents` | Create an open incident. Returns `201` and a `Location` header. |
| `GET /api/incidents` | Return matching incidents with pagination. |
| `GET /api/incidents/{incident_id}` | Return an incident, creation and edit events, and status history. |
| `PATCH /api/incidents/{incident_id}` | Update fields or change lifecycle status. Returns the updated incident and history. |
| `DELETE /api/incidents/{incident_id}` | Hide the incident from reads, searches, and dashboard metrics. Returns `204`. SQLite retains the incident and its audit rows. |

The OpenAPI schema and this guide are available offline. FastAPI's default interactive pages load scripts and styles from a CDN, so those pages are disabled. [FastAPI documentation](https://fastapi.tiangolo.com/how-to/custom-docs-ui-assets/)

## Fields and lifecycle

Creation requires `title`, `description`, `severity`, and `affected_service`. The optional fields are `error_category`, `assigned_engineer`, `root_cause`, and `resolution`. Supported severity values are `critical`, `high`, `medium`, and `low`. `PATCH` applies the fields supplied. Send `null` to clear an optional field. A resolved incident must retain a resolution.

The permitted status path is `open` → `investigating` → `mitigated` → `resolved` → `open`. Include `status_reason` when changing status. Resolution requires notes in `resolution`, which can be saved earlier. Reopening clears `resolved_at` and retains the notes. An update that repeats the current status creates no status history entry. Timestamps are serialized as UTC ISO 8601 datetimes.

## Listing and errors

List responses include `items`, `page`, `page_size`, and `total`. `page` starts at 1. `page_size` defaults to 20 and accepts up to 100. An out-of-range page returns an empty `items` list with the matching `total`.

| Parameter | Behavior |
| --- | --- |
| `q` | Case-insensitive substring search across title, description, service, category, and assignee. |
| `status`, `severity` | Exact lifecycle and severity filters. |
| `affected_service` | Case-insensitive exact service match. |
| `date_from`, `date_to` | Inclusive UTC calendar dates in `YYYY-MM-DD` format. |
| `sort_by` | `created_at` by default, or `severity`. |
| `sort_order` | `desc` by default, or `asc`. Descending severity puts critical incidents first. |

SQLite's built-in case folding applies to ASCII letters. Equal sort keys have stable ordering by creation time and ID.

Incident API errors use one JSON shape. Example for a missing reason:

```json
{
  "error": {
    "code": "missing_reason",
    "message": "Enter a reason for the status change.",
    "fields": [{"field": "status_reason", "message": "Enter a reason for the status change."}]
  }
}
```

Missing incidents return `404`, invalid transitions return `409`, and failed request validation returns `422`. Unavailable storage returns `503`.

## Examples

Run the app on port 8000. Replace `1` with the incident ID returned in the create response.

```bash
curl -i -X POST http://127.0.0.1:8000/api/incidents \
  -H 'Content-Type: application/json' \
  -d '{"title":"Catalog recovery","description":"The synthetic catalog returned 503.","severity":"critical","affected_service":"catalog-api"}'
curl 'http://127.0.0.1:8000/api/incidents?q=catalog&status=open&sort_by=severity&page_size=10'
curl -X PATCH http://127.0.0.1:8000/api/incidents/1 -H 'Content-Type: application/json' \
  -d '{"status":"investigating","status_reason":"Reproduced the synthetic failure."}'
curl -X PATCH http://127.0.0.1:8000/api/incidents/1 -H 'Content-Type: application/json' \
  -d '{"status":"mitigated","status_reason":"Reduced the demo workload."}'
curl -X PATCH http://127.0.0.1:8000/api/incidents/1 -H 'Content-Type: application/json' \
  -d '{"status":"resolved","status_reason":"Confirmed recovery.","resolution":"Restored simulated capacity."}'
curl -X PATCH http://127.0.0.1:8000/api/incidents/1 -H 'Content-Type: application/json' \
  -d '{"status":"open","status_reason":"Observed the failure again."}'
curl http://127.0.0.1:8000/api/incidents/1
curl -i -X DELETE http://127.0.0.1:8000/api/incidents/1
```

## Reliability API

| Method and path | Purpose |
| --- | --- |
| `POST /api/v1/comparisons` | Enqueue independent naive and resilient runs with the same request count and mock config. Returns `202` and a comparison UUID and run IDs. |
| `GET /api/v1/comparisons/{comparison_id}` | Read both run summaries and measured results. |
| `POST /api/v1/simulations` | Enqueue a `naive` or `resilient` run. `request_count: 0` creates a run for custom submissions. |
| `GET /api/v1/simulations` | List up to 30 recent managed runs. |
| `GET /api/v1/simulations/{run_id}` | Read run config, state, cooldown, circuit, metrics, and linked incidents. |
| `POST /api/v1/simulations/{run_id}/requests` | Enqueue a custom synthetic job. Returns `202` for a new job and `200` with the existing job ID for an identical replay. |
| `GET /api/v1/simulations/{run_id}/requests` | List jobs with `offset` and `limit` (maximum 100). |
| `GET /api/v1/requests/{job_id}` | Read one job's state, timestamps, correlation ID, and full attempt history. |
| `GET /api/v1/requests/{job_id}/attempts` | Read attempt results, latency, `Retry-After`, delay, state, and downstream replay metadata. |
| `GET /api/v1/metrics?run_id=ID` | Read the measured metrics for a run. |
| `GET` / `PUT /api/v1/processing` | Read or replace the persisted pause flag, resilient concurrency, outbound capacity, and outbound window. |
| `POST /api/v1/simulations/reset` | Remove managed synthetic runs after pausing, with no processing leases and `{"confirmation":"RESET"}`. Incident and audit records remain. |
| `PUT /mock/external-api/config` | Set the standalone mock's capacity, latency, deadline, outage, and deterministic fault settings. |
| `POST /mock/external-api/submit` | Invoke the standalone synthetic upstream and inspect its HTTP status, headers, and replay behavior. |

An optional `idempotency_key` in a run or comparison body deduplicates identical workload creation. Job submissions require `request_id` (UUID), `customer_id` (`demo-` plus digits), `operation_type`, `payload` (`record_number` and optional `priority`), and a `demo-` prefixed `idempotency_key`. The permitted operations are `transaction_lookup`, `dispute_submission`, and `case_update`. A reused key or UUID with changed input returns `409`. Full queues and exceeding the active-run limit return `429`.

```bash
curl -sS http://127.0.0.1:8000/api/v1/comparisons \
  -H 'Content-Type: application/json' \
  -d '{"request_count":100,"config":{"capacity":20,"window_seconds":5}}'
curl -sS http://127.0.0.1:8000/api/v1/simulations/2
curl -sS 'http://127.0.0.1:8000/api/v1/simulations/2/requests?limit=25'
```

Use the IDs returned by your own run. The standalone mock returns HTTP 429 with `Retry-After`, `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset-After` when its window is full. Matching successful replays return `Idempotency-Replayed: true`. See the [runbook](INCIDENT_RUNBOOK.md) for a curl walkthrough.

## Workload history

`GET /api/v1/history` returns a read-only snapshot of managed runs. The HTML view at `/history` accepts the same query parameters.

```bash
curl 'http://127.0.0.1:8000/api/v1/history?mode=resilient&status=completed&error=server_error&size=5'
```

- Optional `mode` (naive or resilient), `status` (pending, running, completed or failed) and positive `run_id` restrict both lists. A completed run can contain unsuccessful jobs. Blank filters are ignored.
- `error` matches the exact last error code on dead letters only (up to 40 characters). `dead_letters` spans all matching runs, independent of the current run page. Use each job ID at `/api/v1/requests/{id}`.
- `page` and `dead_page` independently select runs and jobs (1–10000, default 1). Both lists use descending ID and `size` (1–25, default 10). Follow `more_runs` and `more_dead` to advance. New records can shift pages between calls. Empty results return empty lists, invalid bounds return 422.
- Each entry in `runs` counts logical jobs. Successful, failed, dead-letter and outstanding jobs are disjoint. Backlog includes waiting, retrying, rate-limited and processing jobs.
- `samples` counts finished attempts including retries, timeouts and replays, excluding expired leases. For each run, `p50_ms`, `p95_ms` and `p99_ms` use measured attempt duration in milliseconds, sorted ascending at one-based rank ceil(percentile × samples / 100). No samples yields null. Queue and retry waits are excluded.
- `timeline_run_id` is the first displayed run or null. Supply `run_id` on page 1 to select one. The UTC `timeline` samples up to 11 evenly spaced instants from creation through completion or observation time, collapsing duplicate times. A job counts if submitted by that instant and still unfinished or completed later. Brief peaks between samples can be missed.
