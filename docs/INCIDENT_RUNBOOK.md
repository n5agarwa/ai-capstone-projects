# Runbook for upstream throttling

## Detect and contain

1. In the [Reliability lab](http://127.0.0.1:8000/reliability), launch the naive/resilient comparison with 100 requests and a capacity of 20 per five seconds.
2. Verify rising HTTP 429 counts and a cooldown deadline in the resilient run. Check **Queued**, **Active workers**, and **Retries**. A closed circuit with 429 responses indicates throttling rather than an availability outage.
3. If the backlog grows, reduce the outgoing request budget or pause processing. The pause stops new claims and lets in-flight calls finish. Compare the budget with upstream capacity before resuming.

## Trace one request

1. Open a request from the processing table. Record its job ID, upstream UUID, and correlation ID.
2. In **Attempt history**, check the HTTP status, `Retry-After`, actual retry delay, next eligibility time, and whether the successful response was a downstream replay.
3. Search the Uvicorn console for the correlation ID. `job_claimed`, `attempt_finished`, and `lease_recovered` show the request's path. Use `run_id` to join `incident_detected` and `incident_mitigated` messages to the same workload.

```bash
curl -sS http://127.0.0.1:8000/api/v1/requests/42
```

A throttled attempt has metadata like this:

```json
{
  "number": 1,
  "http_status": 429,
  "error_code": "rate_limited",
  "retry_after_seconds": 3,
  "retry_delay_ms": 3000,
  "result_state": "rate_limited",
  "circuit_state": "closed"
}
```

## Confirm recovery

1. Verify that dispatch resumes after the cooldown and the queue drains at the configured worker limits.
2. Compare successful jobs with downstream operations and inspect duplicate operations and replay counts. A replay is a reused downstream response. The duplicate-operation count measures distinct effect records for the same upstream request ID.
3. Review the automated incident timeline and look for the mitigation event. Leave unresolved cases with failures or dead letters for review. The default recovery policy marks incidents Mitigated.
4. To check restart behavior safely, pause the app with queued jobs, restart using the same database file, and resume. Expired processing leases are recovered by the worker.

```bash
curl -sS 'http://127.0.0.1:8000/api/v1/metrics?run_id=2'
curl -sS http://127.0.0.1:8000/api/v1/processing
```

## Reproduce a standalone 429

Configure one request per 60 seconds, then submit two different synthetic requests within that window.

```bash
curl -sS -X PUT http://127.0.0.1:8000/mock/external-api/config \
  -H 'Content-Type: application/json' -d '{"capacity":1,"window_seconds":60,"latency_ms":0}'
curl -i http://127.0.0.1:8000/mock/external-api/submit \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"b45796f0-6982-4f63-8e67-88f933a1a61f","customer_id":"demo-1","operation_type":"transaction_lookup","payload":{"record_number":1},"idempotency_key":"demo-runbook-1"}'
curl -i http://127.0.0.1:8000/mock/external-api/submit \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"64ae7c70-9ee2-463a-9b6c-f0bcfe40aab3","customer_id":"demo-2","operation_type":"case_update","payload":{"record_number":2},"idempotency_key":"demo-runbook-2"}'
```

The second distinct submission returns HTTP 429 with a `Retry-After` header and this body:

```json
{"error":{"code":"rate_limited","message":"Synthetic upstream capacity exceeded.","fields":[]}}
```

Use fresh request UUIDs and keys when repeating the exercise. Repeating the first successful submission with exactly the same body returns its stored response.
