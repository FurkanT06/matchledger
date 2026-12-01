# MatchLedger: interview and code review guide

MatchLedger is a local, single-instrument matching service with a C++20 engine, a Java 21 HTTP boundary and independent Python verification. Its useful interview material is the reasoning behind ordering, ownership, retries, recovery and measurement. The implementation was created with AI assistance. Personal authorship, independent coding ability and mastery should be described through work you have actually performed; [RESUME.md](RESUME.md) provides wording for the current state and a conditional version after personal contribution.

## 1. Connect the project to published engineering expectations

[Microsoft's technical interview guide](https://careers.microsoft.com/v2/global/en/hiring-tips/technical-interviewing.html?gcsPageView=support) discusses problem decomposition, design, executable code, testing, algorithm complexity and data-structure tradeoffs. [Amazon's Summer 2027 SDE internship posting](https://www.amazon.jobs/en/jobs/10552937/software-development-engineer-intern-summer-2027-usa) lists programming, data structures/algorithms or object-oriented design, project experience, documentation and critical validation of AI-assisted code. These are concrete reasons to practice explaining this project. Neither source establishes a universal ranking of interview topics or a hiring outcome from having a particular repository.

| Published expectation | Evidence to open in this project | Explanation to practice |
| --- | --- | --- |
| Data structures and complexity | [C++ engine](../cpp/src/engine.cpp) | Why ordered price levels, FIFO lists and an ID index serve different operations |
| Problem decomposition and design | [Java broker](../java/src/matchledger/Broker.java) and [native entry point](../cpp/src/main.cpp) | Which component owns matching, transport, deadlines and durable state |
| Testing and boundary conditions | [Oracle tests](../python/tests/test_oracle.py), [generated comparisons](../python/tests/test_differential.py), [recovery tests](../python/tests/test_native_recovery.py) | How independent expectations and actual process failure exercise different risks |
| Reviewing AI-assisted work and documenting decisions | This guide, [C++ notes](../cpp/README.md), [Java notes](../java/README.md) | A concrete assumption you checked, a change you made and the evidence behind it |

The employer pages above were checked on 2026-12-01. Recheck the actual vacancy's eligibility and interview instructions when applying. The project's strongest current evidence concerns backend systems, data structures and verification.

## 2. Explain the architecture through ownership

```mermaid
flowchart TD
    P["Python oracle and harness"] -->|"HTTP comparisons"| J["Java HTTP boundary"]
    P -->|"Protocol comparisons"| C["C++ matching process"]
    J --> B["One native owner thread"]
    B -->|"One ordered exchange"| C
    C -->|"Durable mode"| W["Command journal"]
```

Java validates JSON and HTTP input, bounds admitted work, assigns deadlines and maps responses. Its broker worker owns the native stdin/stdout exchange. C++ owns the order book, original request receipts, quantity counters and journal. Python computes expected outcomes independently and exercises both the native protocol and the real HTTP service. The Java gateway starts the native child in journal mode; the native differential and core benchmarks deliberately use memory mode. See [Main](../java/src/matchledger/Main.java), [Broker](../java/src/matchledger/Broker.java), [native main](../cpp/src/main.cpp) and [Python oracle](../python/matchledger_tools/oracle.py).

The process boundary makes ownership and failure visible. It also adds pipe I/O, serialization, builds and lifecycle work. A single-language version would be a reasonable simpler implementation. Here the three components provide separate engineering exercises with a shared, explicit protocol.

## 3. Walk through 4 + 7 + 2 without running the code

The [demo](../scripts/demo.py) uses these commands in order. Quantities are units of one synthetic instrument; prices are integer ticks.

| Sequence | Request | Order | Side | Limit | Quantity | Policy |
| ---: | --- | --- | --- | ---: | ---: | --- |
| 1 | `r1` | `first` | SELL | 100 | 4 | GTC |
| 2 | `r2` | `second` | SELL | 100 | 7 | GTC |
| 3 | `r3` | `worse` | SELL | 105 | 8 | GTC |
| 4 | `r4` | `buyer` | BUY | 105 | 13 | IOC |

The incoming buyer can pay at most 105. It takes 4 from `first` at 100, then 7 from `second` at 100, then 2 from `worse` at 105. Better price wins before arrival order; at the same price, `first` precedes `second`. Each trade uses its resting maker's price. The buyer is `FILLED`, with `filled:13`, `remaining:0` and `expired:0`. The surviving ask is 6 units of `worse` at 105. Cancelling it with request `r5` records sequence 5 and `cancelled:6`.

Accepted submitted quantity is `4 + 7 + 8 + 13 = 32`. Matched quantity is 13, and cancellation removes 6:

```text
submitted = 2 × matched + cancelled + expired + open
       32 = 2 × 13      + 6         + 0       + 0
```

The factor of two accounts for the accepted seller and buyer quantities consumed by each trade. Retrying the exact `r4` command after the cancellation returns its original sequence 4 and original three trades with `replayed:true`; current global sequence remains 5. Changing its quantity to 14 while retaining `r4` produces `REQUEST_CONFLICT` and no new sequence or trades. These are assertions in the actual demo, with outcomes checked against the independent model. [Matching code](../cpp/src/engine.cpp); [demo](../scripts/demo.py).

Run the project checks and then the disposable demo from the project root:

```bash
python3 scripts/check.py
python3 scripts/demo.py --output /tmp/matchledger-demo-review.json
```

The demo output path must be new. It also demonstrates an actual test-process exit after journal sync, restart and a same-request retry.

## 4. Know the data structures and their costs

The [engine header](../cpp/include/matchledger/engine.hpp) declares ordered maps for bid and ask levels. Each level owns a `std::list<Order>` and cached remaining quantity. An active-order hash map stores each order's side, price and stable list iterator. Separate hash containers retain accepted IDs and original request receipts. The engine cannot be copied or moved, avoiding copied handles into another engine's lists. [Engine ownership notes](../cpp/README.md).

Let `L` be occupied price levels, `A` active orders, `F` maker orders touched by a taker, and `D` requested book depth. Ignoring bounded identifier lengths, and using expected hash-table costs:

| Operation | Cost and reason |
| --- | --- |
| Rest an order | `O(log L)` to find/create its level, plus list insertion and expected constant hash work |
| Match a taker | `O(F)` traversal and fills, plus `O(log L)` if a remainder creates/finds a resting level; trade response work also scales with `F` |
| Cancel | Expected constant ID lookup, `O(log L)` price-level lookup, constant list erasure |
| Lookup an order | Expected constant hash lookup and a bounded-size order response |
| Read book depth `D` | `O(min(D,L))` per side using cached level totals |
| Retry a request | Expected constant receipt lookup, plus copying and serializing its original outcome/trades |
| Inspect full state / invariants | `O(A + L)` traversal |

Hash operations can degrade beyond their expected bounds. The current add path reserves trade-vector capacity for all active orders, so temporary capacity can be `O(A)` even when few makers trade. That is a concrete allocation tradeoff to profile; the table describes book operations and traversal, not an allocator latency guarantee. The default caps are 4,096 active orders and 100,000 recorded requests. [Implementation and limits](../cpp/src/engine.cpp).

## 5. Separate HTTP waiting from native execution

The [Java boundary](../java/src/matchledger/Gateway.java) has an HTTP admission semaphore. The [broker](../java/src/matchledger/Broker.java) has a bounded `ArrayBlockingQueue` and one native owner thread. HTTP admission and native ownership are different resources.

| Event | Ticket state and response | Ownership consequence |
| --- | --- | --- |
| Admission or native queue is full | 429 `OVERLOADED`, `outcome:"not_submitted"` | No dispatch for that request |
| Deadline wins while queued | CAS changes `QUEUED` to `EXPIRED`; 504 `EXPIRED_BEFORE_DISPATCH` | Worker cannot subsequently claim the expired ticket |
| Worker wins dispatch | CAS changes `QUEUED` to `DISPATCHED` | One worker owns the complete pipe exchange |
| HTTP deadline expires after dispatch | Ticket stays `DISPATCHED`; mutation gets 504 `OUTCOME_UNKNOWN` | HTTP handler ends, but worker retains native ownership |
| A valid native response arrives | Ticket becomes `COMPLETED` | Worker can consume the next queued command |
| Native process/transport fails | Running mutation is uncertain; queued work is not submitted | Broker becomes unavailable and resolves outstanding tickets |

An HTTP timeout releases that handler's admission permit. It does **not** authorize a second worker to write to the native pipe. The original worker must consume the delayed response, or close the failed transport, before another exchange can own that channel. Otherwise a late reply could be assigned to a different command. Dispatch is a conservative uncertainty boundary immediately before transport I/O; it does not prove that C++ received or committed the command. Java tells clients to retry the identical request and does not automatically retry it. [State transitions and counters](../java/README.md).

Deadlines use monotonic time starting when the HTTP handler begins. Executor waiting is outside that budget, and the deadline does not interrupt a slow body read or response write. Health observes the validated child's availability, not guaranteed progress from an alive but stalled process. These details limit what the local server's bounds establish. [Gateway lifecycle and limitations](../java/README.md).

## 6. Identify the durable commit and retry contract

For a new recordable mutation, the native process writes a complete journal frame, calls `fsync`, applies the command in memory and then responds. Business rejections such as cancelling an unknown order also receive a durable original outcome. Malformed commands, conflicting retries, exact retries and new mutations refused at the recorded-request cap do not append a new record. [Native command path](../cpp/src/main.cpp); [journal](../cpp/src/journal.cpp).

| Failure boundary | Recovery behavior |
| --- | --- |
| Before append | That request has no new journal record and can execute on a later retry |
| After successful sync, before apply | Replay executes the committed command and reconstructs its receipt |
| After apply, before the response reaches the caller | The caller may be uncertain; replay and identical retry recover the original outcome |
| Write or sync reports an error | The process stops; a later recovery determines which complete records exist |

The journal starts with a version header. Records contain sequence, byte length, CRC-32 and canonical command. The checksum covers sequence plus command; CRC detects accidental corruption and provides no authentication. Recovery validates consecutive sequence and original request identity as well as framing and checksum. A bounded, unterminated final frame can be truncated to the last valid boundary and synced. Complete corrupt records fail startup. A lifetime advisory exclusive file lock coordinates cooperating local writers. [Exact framing and scope](../cpp/README.md).

The guarantee belongs to one local journal history. Identical retry returns the original result, including an original rejection, instead of reconsidering it against newer state. A changed command with that request ID conflicts. Accepted order IDs also remain reserved after filling, cancellation or expiry. These rules make recovery deterministic. They do not provide replication, cross-host coordination or a distributed exactly-once guarantee. Process-crash tests exercise real exits/restarts; they cannot establish behavior under arbitrary physical power loss or storage faults. [Receipt logic](../cpp/src/engine.cpp); [actual recovery tests](../python/tests/test_native_recovery.py).

## 7. Explain what verification establishes

The [Python oracle](../python/matchledger_tools/oracle.py) stores a flat active-order list and scans/selects eligible makers. C++ uses price maps, FIFO lists and active handles. Expected responses are computed from the model and command history, never from production results. [Hand-calculated cases](../python/tests/test_oracle.py) establish examples before the model is used for comparisons.

The Python suite contains 35 test methods at this documentation checkpoint. Its [generated-history test](../python/tests/test_differential.py) runs 12 fixed seeds with 1,000 commands each. That is 12,000 command outcomes and 12,012 full-state comparisons, including the initial state for each history. The 12 histories are subtests inside one test method, not 12 additional test methods. [Differential checking](../python/matchledger_tools/differential.py) also verifies exact JSON types, checks model invariants after each step and enables native invariants.

On a mismatch, the CLI saves the input prefix and difference. `--trace` replays the inputs. Optional deletion reduction has a finite attempt budget and seeks a shorter reproducer; it provides no globally smallest-counterexample guarantee. These checks cover finite histories from a specific generator. Shared specification misunderstandings, unvisited histories, platform failures and races outside the tested schedules remain possible. Hand cases, unit limits, actual journal/HTTP integration and independent representations are complementary evidence. [Generator](../python/matchledger_tools/generate.py); [native integration](../python/tests/test_native_recovery.py); [HTTP integration](../python/tests/test_http_integration.py).

The [Java tests](../java/test/matchledger/GatewayTests.java) use controlled injected transports and latches to exercise races. The Python HTTP tests launch the actual C++ process. Keep those two layers distinct when explaining a result. Report local test results and remote CI results from their respective run records.

## 8. State exactly what a benchmark measures

| Mode | Inside the measured interval | Main exclusions |
| --- | --- | --- |
| Native memory | C++ parsing, matching, receipts, result JSON and response checksum consumption | Input-file reading, engine construction/destruction, final-state checking, pipes, journal and HTTP |
| Sequential pipe | Python encoding/parsing, actual pipes/scheduling, native parsing and engine/result work | Startup, shutdown, independent comparisons, final-state checks, journal and HTTP |
| Sequential durable HTTP | Python request construction/JSON, new loopback connection, Java admission/queue, native exchange and sync for each newly recorded mutation | Startup, warmup, later recovery checks; per-request latency excludes oracle comparison |

The native/protocol harness uses one warmup and explicit trials, records raw observations and verifies correctness before timing. The durable HTTP harness records every measured request, checks each HTTP outcome and verifies recovery after each trial. Its separately named verified-loop throughput includes the inter-request verification work. Exact retries and conflicts do not create new journal records, so HTTP request count is not fsync count. [Native/protocol measurement](../python/matchledger_tools/benchmark.py); [C++ timed driver](../cpp/tests/benchmark_main.cpp); [durable HTTP measurement](../python/matchledger_tools/http_benchmark.py).

Use a saved report's workload seed/hash, build information, runtime, command mix and raw timings when quoting a result. These are local synthetic observations. Different timing boundaries, corpus lengths, machines or storage make an unsupported speedup comparison misleading. Finite sequential samples do not establish saturation capacity. This guide intentionally supplies no performance number detached from its report.

## 9. Twelve technical questions to practice

### 1. Why divide the service into these components?

Java owns HTTP validation, admission and deadlines; C++ owns the authoritative state and persistence; Python independently evaluates outcomes. The worker serializes transport, so there is one native command order. The benefit is explicit boundaries that can be tested separately. The cost is IPC, JSON processing and child-process lifecycle complexity. A single-language service would reduce that cost. [Architecture sources](../java/src/matchledger/Main.java); [native entry](../cpp/src/main.cpp).

### 2. Why does the buyer trade 4, then 7, then 2?

The two asks at 100 precede the ask at 105 because they offer the buyer a better price. Within 100, the first accepted order has earlier arrival sequence. The buyer's 13 units exhaust 4 and 7, then consume 2 of the eight units at 105. The six-unit remainder belongs to the maker; this IOC buyer has no unfilled quantity. [Executable example](../scripts/demo.py).

### 3. Is cancellation constant time?

The order-ID lookup is expected constant time and the list node can be erased through a stable iterator. The implementation still finds its price level through an ordered map, costing `O(log L)`. Returning the cancelled quantity and updating cached totals require bounded additional work. Hash worst cases and allocation behavior should be qualified separately. [Cancellation implementation](../cpp/src/engine.cpp).

### 4. Why use integer prices and quantities?

The protocol defines price ticks and whole units, so integer comparison gives an unambiguous crossing rule and avoids binary floating-point equality decisions. Bounded price, quantity and request counts keep aggregate quantities within the selected integer range. Conservation is checked as `submitted = 2*matched + cancelled + expired + open`. It catches accounting mistakes beyond an apparently plausible book. [Bounds](../cpp/include/matchledger/engine.hpp); [invariants](../cpp/src/engine.cpp).

### 5. Why are request ID and order ID different?

Order ID identifies an accepted order for its lifetime, including after it becomes terminal. Request ID identifies one logical mutation and its immutable original receipt. Cancelling an unknown order still records that rejection, so retrying the same request later cannot silently cancel an order that appeared afterward. A new intended action requires a new request identity. [Receipt and rejection behavior](../cpp/src/engine.cpp); [reference tests](../python/tests/test_oracle.py).

### 6. What if the process dies after sync but before responding?

The command is already in a complete synced record. Recovery applies it deterministically and rebuilds the original receipt. Retrying the same logical command and request ID obtains that receipt without a second fill. The client cannot infer a rollback from a missing response; it must preserve the identity. The repository's separate fault binary triggers that actual exit boundary. [Journal append](../cpp/src/journal.cpp); [crash/restart demo](../scripts/demo.py).

### 7. Why repair an incomplete tail but refuse complete corruption?

An unterminated last frame has a known previous valid boundary and has not been accepted as a complete record. A malformed complete record could be an acknowledged command whose meaning has been damaged. Skipping it would invent a new history. CRC, length and sequence checks detect several corruption classes; none authenticates the writer. Recovery therefore truncates only the specified incomplete tail and otherwise fails closed. [Recovery implementation](../cpp/src/journal.cpp); [corruption tests](../python/tests/test_native_recovery.py).

### 8. What resolves the queued-timeout/dispatch race?

Both expiry and dispatch try to change the same atomic `QUEUED` state. If expiry wins, dispatch cannot claim it. If dispatch wins, an HTTP timeout reports uncertainty while the worker retains the ticket. The HTTP permit may be released, but the native response remains associated with its original command until consumed. This preserves correlation when the reply is late. [Broker state machine](../java/src/matchledger/Broker.java); [controlled Java tests](../java/test/matchledger/GatewayTests.java).

### 9. What does bounded concurrency guarantee here?

It bounds admitted HTTP handlers, waiting native tickets and concurrent native exchanges. It provides explicit 429 refusal when those admission points fill. The fixed HTTP executor also limits worker growth. It does not bound every accepted TCP connection, interrupt slow socket I/O or prove forward progress from a stalled child. A timeout followed by completion can increment both uncertainty and completion counters. [Bounds, deadlines and metrics](../java/README.md).

### 10. Why trust the oracle, and where can it fail?

Its different representation reduces the chance of repeating the same pointer/index bug. Hand calculations, conservation checks, exact output types and full-state comparisons give additional checks. Both implementations can still share a mistaken interpretation of the specification, and a finite generator misses histories. Reproducible seeds and saved failure prefixes make observed failures investigable; the reducer has bounded effort. [Oracle](../python/matchledger_tools/oracle.py); [differential harness](../python/matchledger_tools/differential.py).

### 11. Which performance number would you put on a résumé?

Only a number from a retained, reproducible report whose exact mode you can explain. State its workload, command count, warmup/trials, environment and verification. Distinguish native memory processing, sequential pipe round trips and durable HTTP latency. A count of HTTP requests includes retries and rejections; only new recorded mutations sync a new frame. The current résumé entry uses architecture/testing evidence instead of an isolated speed claim. [Measurement source](../python/matchledger_tools/benchmark.py); [HTTP measurement](../python/matchledger_tools/http_benchmark.py).

### 12. What would you improve next, and how would you validate it?

One bounded extension is a new read-only order-history query reconstructed from recorded receipts. Specify its output, bounded result size and retry behavior; implement it independently in the reference; compare generated histories, exact retries and restart behavior; then expose a validated HTTP endpoint. Another focused investigation is profiling the current trade-vector reservation before changing allocation strategy. Describe such work as proposed until it is implemented and checked. [Receipt structure](../cpp/include/matchledger/engine.hpp); [Python reference](../python/matchledger_tools/oracle.py).

## 10. Turn the artifact into personal evidence

Start by predicting the demo before running it. Trace one request through input validation, the broker, journal append, matching and reply. Reproduce a test result yourself, then implement a small specified change and add an independent expected case. Keep the change, review notes and observed results in version control. When asked about AI assistance, explain its role and distinguish the generated implementation from the parts you personally reviewed, changed and validated. The [résumé guidance](RESUME.md) keeps those claims separate.
