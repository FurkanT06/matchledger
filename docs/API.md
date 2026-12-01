# HTTP and native protocol, version 1

The default HTTP base is `http://127.0.0.1:8080`. The service supports one synthetic instrument. Prices are integer ticks and quantities are integer units; no currency or market-feed interpretation is implied.

## Values and identities

| Field | Contract |
| --- | --- |
| `request_id`, `order_id` | Case-sensitive ASCII `[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}` |
| `side` | `BUY` or `SELL` |
| `price` | Integer 1 through 1,000,000,000 |
| `quantity` | Integer 1 through 1,000,000 |
| `time_in_force` | `GTC` or `IOC` |
| Book depth | Integer 1 through 100 |

Booleans, numeric strings, decimals, exponents, nulls, unknown fields, and duplicate JSON keys are not coerced into these DTO values. JSON syntax accepts objects/arrays for transport responses and parser testing, but request DTOs require exact flat fields. POST content type is `application/json`, optionally with UTF-8 charset. Bodies are capped at 8,192 bytes including chunked input; malformed UTF-8 and trailing JSON content are rejected.

Accepted order IDs remain reserved after terminal outcomes. Rejected additions do not reserve their order IDs. The same request ID and identical logical command returns its original outcome with `replayed:true`. Changing any command field under that request ID returns a conflict.

## Routes

| Method | Path | Request / response |
| --- | --- | --- |
| POST | `/v1/orders` | Exact six-field order DTO below |
| POST | `/v1/cancels` | Exact `request_id` and `order_id` fields |
| GET | `/v1/book?depth=10` | Top price levels per side, best prices first; default 10 |
| GET | `/v1/orders/{order_id}` | Remaining active order or a missing/terminal error |
| GET | `/v1/stats` | Matching/accounting counters and sequence |
| GET | `/health` | Ready/unavailable status, native startup metadata, queue and handler gauges |
| GET | `/metrics` | JSON application counters and gauges |

Unexpected routes return 404; incorrect methods return 405. Book query parsing rejects unknown or duplicate parameters. There is no HTTP `STATE` endpoint; it is a native diagnostic used by verification.

### Submit an order

```json
{
  "request_id": "sell-1",
  "order_id": "maker-1",
  "side": "SELL",
  "price": 100,
  "quantity": 5,
  "time_in_force": "GTC"
}
```

For a new empty journal the response is:

```json
{
  "ok": true,
  "code": "OK",
  "request_id": "sell-1",
  "order_id": "maker-1",
  "sequence": 1,
  "replayed": false,
  "recorded": true,
  "status": "RESTING",
  "filled": 0,
  "remaining": 5,
  "cancelled": 0,
  "expired": 0,
  "trades": []
}
```

These mutation fields are always present, including in native business rejections. `sequence` increments for each new recorded mutation, including business rejection. Reads and unrecorded errors do not increment it. A replay reports the original sequence, which can be older than the current book sequence.

Each trade has `maker_id`, `taker_id`, `price`, and `quantity`. The array order is execution order. Price is the resting maker's price. A GTC remainder can rest; an IOC remainder becomes `expired` and `remaining` is zero. Status values are `RESTING`, `PARTIALLY_FILLED`, `FILLED`, `EXPIRED`, `PARTIALLY_FILLED_EXPIRED`, `CANCELLED`, or `REJECTED`.

### Cancel

```json
{"request_id":"cancel-1","order_id":"maker-1"}
```

A successful cancel removes the remaining quantity, returning `status:"CANCELLED"` with that quantity in `cancelled`. A previously accepted but terminal order gives `ORDER_NOT_ACTIVE`; an unrecognized ID gives `UNKNOWN_ORDER`.

### Book and order reads

```json
{"ok":true,"code":"OK","sequence":1,"depth":10,"bids":[],"asks":[{"price":100,"quantity":5,"orders":1}]}
```

An active order read wraps `{order_id, side, price, remaining, arrival_sequence}` in an `order` field. Book aggregation uses remaining quantity and order count at each price. Reads reflect all native commands serialized before them; arrival at different HTTP handlers does not itself determine execution order.

## Errors and retry decisions

| HTTP status | Code or condition | Meaning |
| --- | --- | --- |
| 400 | Invalid JSON/schema/query/deadline or `INVALID_COMMAND` | Input is rejected without a matching mutation |
| 404 | `UNKNOWN_ORDER`, `ORDER_NOT_ACTIVE` | Explicit business outcome; a new cancel rejection is recorded |
| 409 | `ORDER_ID_USED`, `ACTIVE_LIMIT` | Recorded business rejection for a new request |
| 409 | `REQUEST_CONFLICT`, `COMMAND_LIMIT` | Unrecorded refusal |
| 413 | Oversized body | More than 8,192 actual bytes |
| 415 | Unsupported content type/charset | POST requires JSON/UTF-8 |
| 429 | `OVERLOADED` | Admission/queue refusal; `not_submitted`; `Retry-After: 1` |
| 503 | `ENGINE_UNAVAILABLE` | `not_submitted` before dispatch, or `unknown` for a dispatched mutation |
| 504 | `EXPIRED_BEFORE_DISPATCH` | Deadline won before native dispatch; `not_submitted` |
| 504 | `OUTCOME_UNKNOWN` | Mutation was dispatched; completion is uncertain to this HTTP caller |
| 504 | `READ_TIMEOUT` | A dispatched read missed its wait deadline |

Gateway errors contain `ok:false`, `code`, and `message`, with `outcome` and request identity where applicable. Unknown mutation outcomes include `retry_same_request:true`. Retry the identical logical mutation and request ID after the service is available; do not invent a new identity to resolve uncertainty. A failure before dispatch is known not submitted by that attempt, but a previous attempt using the same identity may already have committed.

The optional `X-Request-Timeout-Ms` header accepts 1 through 30,000 milliseconds. It bounds the wait from handler entry and queued native dispatch. It does not interrupt body reads/writes or include prior HTTP executor wait. The native worker retains a dispatched exchange after the HTTP deadline; a late response cannot be assigned to another request. See [Java ownership and deadline semantics](../java/README.md).

## Accounting and limits

`STATS` contains `sequence`, `active_orders`, `seen_orders`, `recorded_requests`, `trades`, `matched_quantity`, `submitted_quantity`, `cancelled_quantity`, `expired_quantity`, and `open_quantity`, plus `ok`/`code`.

`submitted_quantity` counts accepted additions on both sides. Thus:

```text
submitted_quantity = 2 * matched_quantity + cancelled_quantity + expired_quantity + open_quantity
```

The default active limit is 4,096. When it is reached, a GTC addition rejects **before matching**, even if it could cross. IOC can still proceed because it cannot rest. The request-receipt limit is 100,000. At that limit new mutations, including cancels, reject; reads and exact retries continue. The service does not evict old receipt identities or silently start a new journal.

## Native line transport

Run `build/matchledger-core --journal PATH` with an existing parent directory, or explicit `--memory` for non-durable testing. Input is one LF-terminated, TAB-separated canonical command. The maximum logical line is 1,024 bytes; an oversized line is fully discarded and produces one invalid-command response. Native numeric tokens have no leading zeros, sign, decimal point, or exponent.

```text
ADD<TAB>request_id<TAB>order_id<TAB>BUY|SELL<TAB>price<TAB>quantity<TAB>GTC|IOC
CANCEL<TAB>request_id<TAB>order_id
BOOK<TAB>depth
ORDER<TAB>order_id
STATS
STATE
PING
```

The first stdout line is a ready object only after successful initialization/recovery:

```json
{"ready":true,"protocol":1,"durable":true,"sequence":0,"recovered_records":0,"truncated_tail_bytes":0,"directory_sync_supported":true}
```

Values reflect the actual journal. Memory mode has `durable:false` and may omit directory metadata. Remaining stdout lines are one JSON response per command; diagnostics go to stderr. Java requires journal mode and validates the protocol and durability handshake. A native response is bounded to 4 MiB by the transport.

Malformed native input returns exactly `{"ok":false,"code":"INVALID_COMMAND","sequence":N}`. `PING` returns `ok:true`, `code:"OK"`, and current sequence. `STATE` adds deterministically ordered active `orders` and the full `stats` object; all bids precede asks, with best price then FIFO on each side.

## Persistence framing

The header is `MATCHLEDGER\t1\n`. Each frame has decimal sequence, decimal command byte length, eight lowercase CRC-32 hex digits, canonical command bytes, and LF. CRC covers `decimal_sequence + '\t' + canonical_command`. Every new frame is synced before application. See [the native journal contract](../cpp/README.md#journal-format-and-commit-boundary) for incomplete-tail repair, complete-corruption refusal, file/lock guards, and test-only faults.
