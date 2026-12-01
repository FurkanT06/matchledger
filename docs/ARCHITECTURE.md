# Architecture and decisions

MatchLedger is a local, bounded service for one synthetic order book. It is designed to make state ownership, commit boundaries, and verification inspectable. The scope deliberately permits a complete implementation and reproducible failure demonstrations.

## 1. One authoritative writer

The Java broker has one worker that writes a native command and consumes its response before sending another. The C++ engine owns all book state, accepted order IDs, request receipts, counters, and journal recovery. No Java cache or Python expected result participates in a production decision.

This creates a total sequence of recorded mutations and avoids locks inside the book. It also limits throughput to one worker and one instrument. A slow `fsync` stalls that worker. Scaling would require a deliberate partitioning scheme, cross-partition semantics, and new recovery/ordering tests; it is not achieved by adding HTTP threads.

The native process boundary was chosen over JNI to keep transport, startup, exit, malformed response, and recovery behavior directly inspectable. Pipes and JSON add scheduling/serialization costs. The separate native, pipe, and HTTP measurements expose those costs without presenting their ratios as a controlled optimization result.

## 2. Price levels and stable handles

Bid and ask sides use ordered maps; each price level owns a FIFO `std::list<Order>` and cached aggregate quantity. The active-ID hash map stores the side, price, and list iterator. Accepted IDs survive terminal outcomes in a separate set. Receipts store the canonical command and original outcome.

Better prices are consumed before worse prices. Within a level, the oldest order is consumed first, at the resting maker's price. A surviving GTC taker rests at its own limit with its original arrival sequence. IOC leftover expires immediately.

Cancellation avoids scanning the whole book, but includes an `O(log L)` level lookup. Matching traverses `F` maker fills, with any resting level insertion additionally `O(log L)`. Receipt replay must still copy/serialize the original trades. These are expected hash bounds, not adversarial worst-case latency promises. Full details are in [cpp/README.md](../cpp/README.md).

The engine is neither copyable nor movable because cached iterators refer to its owned lists. The journal uses RAII for descriptor/lock ownership. Standard containers provide lifetime management; this project does not implement a custom allocator or lock-free matching structure.

## 3. Stable request outcomes

The request identity and order identity serve different purposes. A request ID identifies one logical mutation and its original outcome. An accepted order ID identifies an order permanently, even after fill, cancellation, or expiry.

An exact retry returns its original sequence and trade list with `replayed:true`. A changed command under an existing request ID returns `REQUEST_CONFLICT`. A new syntactically valid request rejected by business rules still receives a recorded outcome. For example, a cancellation of an unknown ID remains an unknown-ID rejection on retry even if a later request creates that order ID.

Keeping failures stable is necessary for unambiguous retry semantics. It consumes journal and receipt capacity. At the 100,000-request limit, reads and exact retries remain possible, while new mutations—including cancels—are refused. There is no implicit eviction that could turn an old retry into a new action.

## 4. Persist before applying

For each new recordable mutation, the core appends a complete command frame, calls `fsync`, applies the command, and emits the result. Commands, including business rejections, are replayed deterministically to rebuild state and original receipts.

| Failure boundary | State at this known failure boundary | Recovery and retry |
| --- | --- | --- |
| Before append | No recorded operation from that attempt | Retry can execute as a new request |
| After sync, before state application | The request can be committed without a response | Replay applies it; exact retry returns its original outcome |
| After application, before response | In-memory and journal state include the operation; response absent | Replay reconstructs it; exact retry does not repeat the fill |
| During/after an uncertain append or sync error | The write may be partly or completely present | Stop; validate the journal on restart; never continue as though the write succeeded |

An HTTP caller cannot infer these internal boundaries from a missing response. Failures after dispatch remain unknown until recovery and an identical-request retry resolve the outcome; even a test-induced exit before append is conservatively unknown to Java after dispatch.

The original frame format has version, length, sequence and IEEE CRC-32. CRC is an accidental-damage check, not authentication. Recovery requires consecutive valid frames and deterministic new request identity. A bounded incomplete final frame can be truncated; complete corruption fails closed. An existing empty file is invalid because it could be a truncated established journal.

The file has one advisory exclusive writer. Its parent must exist; the launcher creates missing directory entries and syncs them. Native startup syncs the immediate parent when supported and reports whether directory sync is supported. New journal files use restrictive mode `0600`. These mechanisms do not establish distributed durability or arbitrary power-loss guarantees.

## 5. Deadlines preserve execution ownership

An HTTP handler admission permit bounds active handlers. A separate bounded queue holds waiting native tickets. One native worker owns a dispatched ticket. These resources have different lifetimes.

If the deadline wins while a ticket is queued, the broker transitions it to `EXPIRED`; it cannot later execute. If dispatch wins first, the HTTP wait may time out but the ticket remains `DISPATCHED`. The handler can release its admission permit while the native worker continues to own the outstanding exchange. That worker consumes the late response before accepting another native command, preventing response misassociation.

The state transition defines conservative uncertainty: dispatch means the worker claimed the exchange, not proof that bytes reached the engine. An error after it therefore produces `unknown` for a mutation. Java does not automatically retry or restart the child.

The deadline starts when the handler begins; it excludes earlier waiting in the HTTP executor. It does not interrupt slow body reads or response writes. Health bypasses native admission but still shares the HTTP executor. These are important limits of the standard-library local server. See [the full Java state table](../java/README.md).

## 6. Validate at each boundary

HTTP input is bounded by actual bytes, not a trusted Content-Length. The JSON parser rejects duplicate keys, malformed Unicode, excessive nesting, trailing content, and overflowing integers. DTOs accept exact keys and canonical identifiers and integers. The native parser independently validates its own line contract; a command too long is discarded as a whole instead of executing its suffix.

The native transport validates the protocol/durability handshake and checks response correlation. Complete results are not reassigned across requests after timeout. Business rejection remains distinct from transport unavailability.

The server binds loopback and checks local Host/Origin. It has no authentication/TLS layer or public-service claim. A hardened public deployment would need a separate design, including a more complete connection/body/write timeout policy.

## 7. An independent representation for expected results

The Python reference stores active orders in a plain list and scans for the next eligible maker. It does not import C++ types, handles, matching helpers, or recorded production results to create expectations. Different representation reduces shared implementation failure modes, although all implementations still follow the same written specification.

Manually calculated examples anchor the reference. Generated histories then compare every result with exact JSON types and compare complete state, including counters, at a defined interval. Native and reference invariants also check quantity conservation, ordering, and capacity. A failing prefix can be saved, replayed, and reduced by bounded deletion search.

Generated tests cover finite histories; they are not exhaustive formal verification. Native internal invariants are not an independent oracle. Latch-controlled Java transport tests isolate deterministic scheduling behavior; real HTTP/subprocess/crash tests cover the integration boundary separately.

## 8. Measurement definitions are part of the result

Native timing includes parsing, matching, receipts, result encoding and result consumption, but excludes I/O and durability. Pipe timing includes the Python client and both pipes, but excludes HTTP and journaling. HTTP timing includes real loopback requests and journal syncing for new recorded mutations. Exact retries and conflicts do not sync a new record, and the report counts that operation mix.

Warmups and measured trials are separate. The harness retains raw values, corpus hashes, seeds, runtime/compiler details, and correctness gates. HTTP p99 is omitted below 1,000 samples. Finite local trials on an uncontrolled shared runner do not establish a latency SLA, saturation capacity, speedup, or real financial workload performance.

## Deliberate next design choices

If the bounded system needed to evolve, the most consequential changes would be checkpoint/compaction with durable receipt retention, multi-instrument partitioning, authenticated service boundaries, and connection-aware cancellation/admission. Each changes a current invariant and needs a new contract and failure tests. None is represented as already implemented.
