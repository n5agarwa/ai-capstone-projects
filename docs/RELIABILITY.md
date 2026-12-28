# Reliability design

## Rate limiting and backpressure

The synthetic upstream tracks admitted calls in a per-run sliding window using a monotonic clock. Standalone curl traffic has its own scope. Each resilient worker shares one outbound window in the application process, and the scheduler admits work only if it has a concurrency slot and rate budget. Naive runs bypass those resilient controls and make one attempt per logical request, with a local cap of 24 in-flight calls. Eight active runs are allowed and each run has a configured maximum queue depth. Saturation rejects new work with HTTP 429 while retained jobs stay queryable.

## Retries, cooldown, and circuit breaker

First retry delay starts from the configured base. The nominal delay doubles on later attempts up to the configured maximum. Equal jitter picks a delay between half and all of that nominal value. A valid `Retry-After` in delta seconds or HTTP date can extend the delay beyond the backoff cap. A 429 also holds new calls for that run until cooldown expires. Already in-flight calls can still finish or be throttled. [HTTP Semantics, Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)

Timeouts and transient responses (408, 429, 500, 502, 503, 504) can be retried. Permanent failures such as 400, 401, and 403 end the job immediately. A resilient job that uses its attempt budget on transient failures enters `dead_letter`. The attempt budget includes the initial call and expired claims. Review the trace before submitting a new job to a different synthetic run.

The circuit is closed during routine processing. Repeated availability failures open it and hold outbound calls. After its configured wait, one half-open probe is admitted. A successful probe closes the circuit. A failed probe reopens it. HTTP 429 stays on the cooldown path and does not increment the availability failure streak. A healthy probe requires a successful response. Finished runs with insufficient recovery evidence can retain an open circuit and an active incident for review.

## Persistence and delivery

Claims increment the attempt count and write a token, expiry, and attempt row atomically. HTTP occurs outside the SQLite transaction. A stale worker cannot finish a job after losing its lease. A sweep records expired claims and reschedules jobs with attempts remaining. Queue state, pause settings, cooldown, circuit state, receipts, and incident history survive a restart.

Queue delivery can happen more than once when a worker loses the response or its lease. Exactly-once delivery cannot be guaranteed solely by the queue. The synthetic downstream makes effects idempotent within each scope by storing the response and identity under a unique key in the same transaction. It can commit a success, delay the response beyond the worker's deadline, and replay that success without executing the operation again. Same-key or same-request-ID submissions with changed input are rejected. Only bounded synthetic fields enter the mock and queue; logs contain trace metadata and outcome fields.

## SQLite and local scope

- `BEGIN IMMEDIATE` transactions serialize writers. Conditional updates and lease tokens protect claims and outcomes. SQLite remains a single-writer store, so keep write transactions short. [SQLite transaction documentation](https://www.sqlite.org/lang_transaction.html)
- Run a single Uvicorn process. Worker concurrency is asynchronous within that process. Runtime rate windows and deterministic fault counters start fresh on restart. The persisted cooldown, circuit deadlines, and downstream deduplication records still apply. A multi-process deployment would need a shared outbound budget and mock rate state.
- Monotonic time measures latency, enforces in-process deadlines, and governs rate windows. UTC timestamps allow retries, cooldowns, and leases to be resumed across process restarts. The test harness can advance both through a virtual clock.
- The mock is in-process and bounded to synthetic operations. Its results demonstrate policy behavior, and comparison timings describe this local environment.

## Recovery evidence and metrics

The resilient run opens one incident per observed throttle, error-rate, open-circuit, or backlog condition. The monitor records queue size and attempts at detection and adds recovery events. It marks an investigating incident mitigated after the run drains, the circuit closes, and a successful job is recorded after detection and the last throttle. Error-rate incidents also need the recent error window to recover. Optional auto-resolution requires every logical job to succeed.

Successful and failed counts come from logical jobs. HTTP counts and retries come from attempt rows, so one job can contribute multiple 429 responses. Average latency includes finished HTTP attempts and client timeouts. Interrupted leases have no measured response time. Throughput is successful jobs divided by elapsed run time, including queueing. Queue recovery duration runs from the first throttle to completion when a later success was observed. Downstream operations and their duplicate count come from persisted receipt rows, with successful replays shown separately.
