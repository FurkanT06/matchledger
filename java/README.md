# Java gateway: ownership and failure semantics

Java 21's standard-library HTTP server exposes one synthetic instrument through a single journal-backed C++ child. Java validates and schedules requests; C++ owns matching, idempotency, and persistence. Start from the project root with `python3 scripts/serve.py`; see [Main](src/matchledger/Main.java) for direct CLI options. Direct Java startup requires an existing journal parent directory.

## Two different bounds

| Boundary | What it bounds | When capacity becomes available |
| --- | --- | --- |
| HTTP admission semaphore, `--max-in-flight` (default 64) | Handlers processing native endpoints, including body validation, waiting, and response writing | Handler `finally`, including validation failure or HTTP timeout |
| Native `ArrayBlockingQueue`, `--queue-capacity` (default 32) | Tickets waiting in the queue | Worker removes a ticket, queued expiry removes it, or shutdown drains it |
| One native worker | At most one worker-owned ticket and one pipe request/response exchange | Complete response consumed, or transport closed after failure/shutdown |

[Gateway](src/matchledger/Gateway.java) also uses a fixed HTTP worker pool of `max-in-flight + 2` and an executor queue of `max-in-flight`. If that executor saturates, `CallerRunsPolicy` runs the task on the submitting dispatcher instead of creating more workers. These bounds do not bound every accepted TCP connection. Health and metrics bypass the admission semaphore, but share the HTTP executor. Either admission or native-queue refusal returns **429 `OVERLOADED`**, `outcome:"not_submitted"`, and `Retry-After: 1`.

## Broker state transitions

Every [Broker](src/matchledger/Broker.java) ticket starts in `QUEUED`, including tickets immediately refused by `submit`. Atomic state transitions decide whether expiry or dispatch wins.

| From | Trigger | To | Result |
| --- | --- | --- | --- |
| `QUEUED` | Capacity unavailable | `REJECTED` | 429; never dispatched |
| `QUEUED` | Engine unavailable or shutdown | `REJECTED` | 503; never dispatched |
| `QUEUED` | Deadline expires before worker claims dispatch | `EXPIRED` | 504 `EXPIRED_BEFORE_DISPATCH`; `not_submitted` |
| `QUEUED` | Worker wins dispatch CAS | `DISPATCHED` | Worker owns the exchange |
| `DISPATCHED` | Valid, correlated native response | `COMPLETED` | Native outcome and mapped HTTP status |
| `DISPATCHED` | Transport/protocol failure or shutdown | `COMPLETED` | 503 `ENGINE_UNAVAILABLE`; mutation outcome `unknown` |
| `DISPATCHED` | HTTP wait deadline expires | **No change** | 504 `OUTCOME_UNKNOWN` for mutation; `READ_TIMEOUT` for read |

`EXPIRED`, `REJECTED`, and `COMPLETED` are terminal. An interrupted waiter uses the same before/after-dispatch rules and preserves its interrupt flag. Dispatch means the worker claimed ownership immediately before transport I/O; it does not prove the native process received or committed the command. Therefore an error after that boundary is conservatively uncertain.

The deadline uses monotonic time from entry into the HTTP handler. `X-Request-Timeout-Ms` overrides the default within 1–30000 ms. Time waiting in the HTTP executor is outside that budget.

### A timeout does not release native ownership

An HTTP timeout releases the handler's admission permit, while a dispatched ticket remains owned by the native worker. That worker must consume its eventual response before sending another command. This prevents a late response being assigned to the next request. A client disconnect likewise does not roll back accepted execution.

Unknown mutation responses include `request_id` and `retry_same_request:true`. The client can retry the identical logical command and request ID against the core's idempotency contract. Java does not retry automatically. The `unknown_after_dispatch` counter can overlap `completed`: a timed-out mutation may later produce a valid response. `COMPLETED` is a terminal ticket state; the metric `completed` counts validated native responses, not terminal transport failures.

## HTTP contract

| Method and path | Input / result |
| --- | --- |
| `POST /v1/orders` | Exact JSON keys: `request_id`, `order_id`, `side`, `price`, `quantity`, `time_in_force` |
| `POST /v1/cancels` | Exact JSON keys: `request_id`, `order_id` |
| `GET /v1/book?depth=10` | Default depth 10; range 1–100; no unknown or duplicate parameters |
| `GET /v1/orders/{order_id}` | Active order or explicit missing/terminal status |
| `GET /v1/stats` | Authoritative native counters |
| `GET /health` | 200 ready or 503 unavailable; startup durability/protocol and queue/in-flight gauges |
| `GET /metrics` | JSON counters and gauges; available even when native execution is unavailable |

[Command](src/matchledger/Command.java) enforces flat DTOs, ASCII identifiers, integer price/quantity bounds, and canonical native tokens. [Json](src/matchledger/Json.java) rejects duplicate keys, malformed UTF-8/surrogates, excessive nesting, overflow, and trailing content. POST bodies require `application/json` with optional UTF-8 charset and are capped at **8192 actual bytes**, including chunked bodies. [Reply](src/matchledger/Reply.java) maps native business errors to HTTP statuses.

## Shutdown and limits

Shutdown marks the broker unavailable, rejects queued work as `not_submitted`, and resolves a running mutation as `unknown`. [NativeProcess](src/matchledger/NativeProcess.java) terminates the child, with bounded waits and forced termination if necessary. The broker joins its worker, then the gateway stops HTTP handling and shuts down its executor. A response cannot be guaranteed to reach a disconnected client. Restart requires restarting the gateway; journal recovery remains the core's responsibility.

The server binds `127.0.0.1`, checks local Host/Origin, and emits `no-store`/`nosniff`. It has no authentication or public-deployment claim. Health confirms a validated journal-mode child remains available; it is not a progress watchdog for a living but stalled process. The application deadline does not interrupt a slow body read or response write. Bounded workers and byte limits therefore do not establish slow-client DoS protection.

## Evidence to inspect

[GatewayTests](test/matchledger/GatewayTests.java) uses explicit checks and latch-controlled injected transports for queue, deadline, correlation, shutdown, and permit-restoration cases. Its HTTP tests exercise real TCP with that injected transport. Separate [HTTP integration tests](../python/tests/test_http_integration.py) exercise Java, the actual native child, the journal, concurrent requests, and crash/restart recovery. These are different verification layers.
