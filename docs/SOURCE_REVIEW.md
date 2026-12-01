# Source review and design provenance

Review date: **November 30, 2026 — America/New_York**.

This is a targeted review of eight public repositories, with source, tests, and
license files pinned to the inspected commits. It is not an exhaustive internet
survey, an upstream security audit, or a claim that MatchLedger introduces a new
matching algorithm. The goal was to identify concrete engineering practices and
make their application here inspectable.

**No upstream tests were executed, and no upstream code was copied into
MatchLedger.** The listed projects are research references, not dependencies.
MatchLedger contains an original, AI-assisted implementation using C++20,
Java21, Python's standard library, and POSIX file operations. The license links
record the provenance of the reviewed material; Hypothesis explicitly identifies
exceptions to its repository-wide default license.

## 1. LevelDB — commit boundaries and damaged-log tests

Commit: [`29465588d3dfdc80fba5e198037582b8fdb5dd60`](https://github.com/google/leveldb/tree/29465588d3dfdc80fba5e198037582b8fdb5dd60).
License: [BSD 3-Clause](https://github.com/google/leveldb/blob/29465588d3dfdc80fba5e198037582b8fdb5dd60/LICENSE).

Inspected implementation: [log_writer.cc](https://github.com/google/leveldb/blob/29465588d3dfdc80fba5e198037582b8fdb5dd60/db/log_writer.cc)
and [db_impl.cc](https://github.com/google/leveldb/blob/29465588d3dfdc80fba5e198037582b8fdb5dd60/db/db_impl.cc).
Inspected tests: [log_test.cc](https://github.com/google/leveldb/blob/29465588d3dfdc80fba5e198037582b8fdb5dd60/db/log_test.cc)
and [recovery_test.cc](https://github.com/google/leveldb/blob/29465588d3dfdc80fba5e198037582b8fdb5dd60/db/recovery_test.cc).

**Observed:** the log writer frames and checksums records, while the database
write path separately handles a requested durable sync before applying the batch
to the memtable. A sync error makes future writes fail because the log's outcome
is indeterminate. Tests distinguish truncation, bad lengths, checksums, append,
and reopening. A writer's `Flush()` alone is not the durable commit boundary.

**Applied here:** [journal.cpp](../cpp/src/journal.cpp) writes an entire command,
calls `fsync`, then allows in-memory application and acknowledgement. Complete
corrupt records fail recovery; a bounded unterminated final frame may be repaired.
See [native recovery tests](../python/tests/test_native_recovery.py).

**Scope boundary:** no LevelDB code, CRC32C implementation, block/fragment format,
memtables, SSTables, compaction, snapshots, or database API. MatchLedger's ASCII
frame format and IEEE CRC-32 implementation are separate designs.

## 2. CppTrader — explicit order and price-level lifecycles

Commit: [`d9625c83e4d592eff65281b00e3e79348d413eeb`](https://github.com/chronoxor/CppTrader/tree/d9625c83e4d592eff65281b00e3e79348d413eeb).
License: [MIT](https://github.com/chronoxor/CppTrader/blob/d9625c83e4d592eff65281b00e3e79348d413eeb/LICENSE).

Inspected implementation: [order_book.cpp](https://github.com/chronoxor/CppTrader/blob/d9625c83e4d592eff65281b00e3e79348d413eeb/source/trader/matching/order_book.cpp)
and [market_manager.cpp](https://github.com/chronoxor/CppTrader/blob/d9625c83e4d592eff65281b00e3e79348d413eeb/source/trader/matching/market_manager.cpp).
Inspected tests: [test_matching_engine.cpp](https://github.com/chronoxor/CppTrader/blob/d9625c83e4d592eff65281b00e3e79348d413eeb/tests/test_matching_engine.cpp).

**Observed:** order removal updates level quantities, unlinks the order, and
deletes an empty level. Matching handles remaining quantities and time-in-force
rules explicitly. Scenario tests assert both remaining order counts and volume,
including IOC behavior.

**Applied here:** [engine.hpp](../cpp/include/matchledger/engine.hpp) and
[engine.cpp](../cpp/src/engine.cpp) use owned standard-library maps/lists, stable
active-order handles, cached level quantities, and explicit GTC/IOC outcomes.
[C++ tests](../cpp/tests/test_main.cpp) check maker prices, price/time priority,
partial fills, middle-order cancellation, and quantity conservation.

**Scope boundary:** no intrusive containers, memory pools, exchange feeds,
market/stop/trailing/FOK orders, or CppTrader callbacks. There is one synthetic
instrument and no exchange-performance claim. Actual cancellation complexity is
documented in [the native README](../cpp/README.md).

## 3. Boost.Graph — compare implementations, inspect preconditions

Commit: [`e62d023c0bef25b748f4b3d8a5af0e4769bfa627`](https://github.com/boostorg/graph/tree/e62d023c0bef25b748f4b3d8a5af0e4769bfa627).
License: [Boost Software License 1.0](https://github.com/boostorg/graph/blob/e62d023c0bef25b748f4b3d8a5af0e4769bfa627/LICENSE).

Inspected implementation: [dijkstra_shortest_paths.hpp](https://github.com/boostorg/graph/blob/e62d023c0bef25b748f4b3d8a5af0e4769bfa627/include/boost/graph/dijkstra_shortest_paths.hpp).
Inspected tests: [dijkstra_no_color_map_compare.cpp](https://github.com/boostorg/graph/blob/e62d023c0bef25b748f4b3d8a5af0e4769bfa627/test/dijkstra_no_color_map_compare.cpp)
and [astar_search_test.cpp](https://github.com/boostorg/graph/blob/e62d023c0bef25b748f4b3d8a5af0e4769bfa627/test/astar_search_test.cpp).

**Observed:** Dijkstra's implementation checks its negative-edge precondition.
The comparison test runs two implementations and compares predecessor and
distance maps; A* tests also inspect concrete distances and edge-case behavior.

**Applied here:** this was reviewed while considering a graph-routing project.
The transferable validation lesson is comparing independently produced complete
results. MatchLedger's [Python oracle](../python/matchledger_tools/oracle.py)
uses list scans instead of the C++ price-level tree and handle representation.
[Differential tests](../python/tests/test_differential.py) compare full responses
and state, alongside hand-calculated cases and invariants.

**Scope boundary:** no graph algorithm, Boost dependency, property-map abstraction,
or routing feature was implemented. Agreement between implementations increases
confidence but does not prove correctness or eliminate shared specification errors.

## 4. LMAX Disruptor — bounded capacity and single-owner sequencing

Commit: [`c871ca49826a6be7ada6957f6fbafcfecf7b1f87`](https://github.com/LMAX-Exchange/disruptor/tree/c871ca49826a6be7ada6957f6fbafcfecf7b1f87).
License: [Apache 2.0](https://github.com/LMAX-Exchange/disruptor/blob/c871ca49826a6be7ada6957f6fbafcfecf7b1f87/LICENCE.txt).

Inspected implementation: [SingleProducerSequencer.java](https://github.com/LMAX-Exchange/disruptor/blob/c871ca49826a6be7ada6957f6fbafcfecf7b1f87/src/main/java/com/lmax/disruptor/SingleProducerSequencer.java).
Inspected tests: [SequencerTest.java](https://github.com/LMAX-Exchange/disruptor/blob/c871ca49826a6be7ada6957f6fbafcfecf7b1f87/src/test/java/com/lmax/disruptor/SequencerTest.java).

**Observed:** capacity checks account for consumer progress before wraparound;
claiming and publishing are separate operations. Tests cover exhaustion,
publication visibility, remaining capacity, and single-producer assumptions.

**Applied here:** [Broker.java](../java/src/matchledger/Broker.java) has a bounded
`ArrayBlockingQueue` and exactly one native-transport owner. Queued, dispatched,
expired, and completed states make ownership visible. A caller timing out after
dispatch does not create a second native execution slot or discard the pending
response. [GatewayTests](../java/test/matchledger/GatewayTests.java) exercise these
transitions with controlled fake-transport races.

**Scope boundary:** no Disruptor dependency, ring buffer, custom memory barriers,
busy-spin strategy, lock-free claim, or low-latency equivalence. The selected JDK
queue keeps the concurrency argument small enough to inspect.

## 5. resilience4j — admission permits and recovery of capacity

Commit: [`aa9aacb8cb5333f2dee2590ff07f05f2c942d602`](https://github.com/resilience4j/resilience4j/tree/aa9aacb8cb5333f2dee2590ff07f05f2c942d602).
License: [Apache 2.0](https://github.com/resilience4j/resilience4j/blob/aa9aacb8cb5333f2dee2590ff07f05f2c942d602/LICENSE.txt).

Inspected implementation: [SemaphoreBulkhead.java](https://github.com/resilience4j/resilience4j/blob/aa9aacb8cb5333f2dee2590ff07f05f2c942d602/resilience4j-bulkhead/src/main/java/io/github/resilience4j/bulkhead/internal/SemaphoreBulkhead.java).
Inspected tests: [SemaphoreBulkheadTest.java](https://github.com/resilience4j/resilience4j/blob/aa9aacb8cb5333f2dee2590ff07f05f2c942d602/resilience4j-bulkhead/src/test/java/io/github/resilience4j/bulkhead/internal/SemaphoreBulkheadTest.java).

**Observed:** permission acquisition, rejection, completion, and release are
explicit lifecycle operations. Tests exhaust available permits, complete work,
and verify that capacity returns and later calls can enter.

**Applied here:** [Gateway.java](../java/src/matchledger/Gateway.java) uses a
semaphore to cap admitted HTTP handlers and releases acquired permits in
`finally`. The separately bounded native queue and single worker retain their own
ownership. Java tests check rejection and permit restoration after HTTP timeout,
alongside dispatch-time uncertainty and shutdown behavior.

**Scope boundary:** no resilience4j dependency, circuit breaker, automatic mutation
retry, or replicated-service resilience claim. HTTP admission capacity and native
execution capacity are deliberately distinct and separately observable.

## 6. Spring Petclinic — validation at the controller boundary

Commit: [`6b2ad3e46f086bcafdb102314a605e837f582e1e`](https://github.com/spring-projects/spring-petclinic/tree/6b2ad3e46f086bcafdb102314a605e837f582e1e).
License: [Apache 2.0](https://github.com/spring-projects/spring-petclinic/blob/6b2ad3e46f086bcafdb102314a605e837f582e1e/LICENSE.txt).

Inspected implementation: [OwnerController.java](https://github.com/spring-projects/spring-petclinic/blob/6b2ad3e46f086bcafdb102314a605e837f582e1e/src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java).
Inspected tests: [OwnerControllerTests.java](https://github.com/spring-projects/spring-petclinic/blob/6b2ad3e46f086bcafdb102314a605e837f582e1e/src/test/java/org/springframework/samples/petclinic/owner/OwnerControllerTests.java).

**Observed:** this is an **MVC controller**, returning views and redirects.
Validation errors are handled before saving. MockMvc tests cover successful
submission, invalid fields, model errors, and expected views or redirects.

**Applied here:** [Command.java](../java/src/matchledger/Command.java) validates
exact DTO fields before dispatch; [Json.java](../java/src/matchledger/Json.java)
checks JSON/UTF-8 boundaries. [Real HTTP tests](../python/tests/test_http_integration.py)
verify error status, duplicate keys, integer bounds, content type, and body limits
without mutating the matching state.

**Scope boundary:** Petclinic was not used as a REST reference. No Spring,
Thymeleaf, persistence entities, veterinary domain, or Petclinic code was imported.
MatchLedger uses the JDK HTTP server and its own explicit request contract.

## 7. Hypothesis — stateful histories, invariants, reproducible failures

Commit: [`b1841830afc2504199a6f7d2519f6b9db03742d7`](https://github.com/HypothesisWorks/hypothesis/tree/b1841830afc2504199a6f7d2519f6b9db03742d7).
License: [MPL 2.0 default, with explicitly noted exceptions](https://github.com/HypothesisWorks/hypothesis/blob/b1841830afc2504199a6f7d2519f6b9db03742d7/LICENSE.txt).

Inspected implementation: [stateful.py](https://github.com/HypothesisWorks/hypothesis/blob/b1841830afc2504199a6f7d2519f6b9db03742d7/hypothesis/src/hypothesis/stateful.py).
Inspected tests: [test_stateful.py](https://github.com/HypothesisWorks/hypothesis/blob/b1841830afc2504199a6f7d2519f6b9db03742d7/hypothesis/tests/cover/test_stateful.py).

**Observed:** state-machine execution checks invariants before and between rules,
records executed steps, and performs teardown in a protected cleanup path. Tests
cover saved failures, invariants, teardown failures, and minimized examples.

**Applied here:** [generate.py](../python/matchledger_tools/generate.py) produces
seeded operation histories; [differential.py](../python/matchledger_tools/differential.py)
compares them with an independent model and records failure traces. Its optional
deletion reducer has a finite attempt budget. Hand-calculated
[oracle tests](../python/tests/test_oracle.py) also validate the model itself.

**Scope boundary:** Hypothesis is not installed or embedded in the runtime/test
harness. The original stdlib generator does not implement Hypothesis strategies,
its shrinking engine, example database, or a global minimal-counterexample
guarantee. Seeded differential testing is finite evidence, not exhaustive proof.

## 8. pyperf — warmups, raw observations, honest measurement scope

Commit: [`5d1ee0dd5aaa825982401c617638a607c865d203`](https://github.com/psf/pyperf/tree/5d1ee0dd5aaa825982401c617638a607c865d203).
License: [MIT](https://github.com/psf/pyperf/blob/5d1ee0dd5aaa825982401c617638a607c865d203/COPYING).

Inspected implementation: [_worker.py](https://github.com/psf/pyperf/blob/5d1ee0dd5aaa825982401c617638a607c865d203/pyperf/_worker.py).
Inspected tests: [test_runner.py](https://github.com/psf/pyperf/blob/5d1ee0dd5aaa825982401c617638a607c865d203/pyperf/tests/test_runner.py).

**Observed:** the worker distinguishes warmups and measured values, accounts for
loop counts, and collects metadata. Runner tests cover calibration, metadata,
JSON output, subprocess pipes, and timeout handling.

**Applied here:** [benchmark.py](../python/matchledger_tools/benchmark.py) verifies
the corpus first, records warmups/raw trials and runtime/binary metadata, and
separates native in-memory work from pipe round trips. The
[native driver](../cpp/tests/benchmark_main.cpp) explicitly lists work inside and
outside its timer. [http_benchmark.py](../python/matchledger_tools/http_benchmark.py)
measures the durable HTTP path separately.

**Scope boundary:** no pyperf dependency, automatic calibration, CPU isolation,
statistical significance claim, or transfer of an upstream performance number.
Reported measurements describe this implementation, its stated workload, and the
recorded environment; in-memory throughput is not durable HTTP throughput.

## Reviewer pathway through MatchLedger

These are inspection routes, not claims that reading a file substitutes for
running its checks. The repository's own results must be reproduced independently
of the upstream source review.

| Question to assess | Implementation | Evidence to inspect |
|---|---|---|
| Does matching preserve price/time priority and quantities? | [engine.cpp](../cpp/src/engine.cpp) | [Hand-calculated native cases](../cpp/tests/test_main.cpp), [independent oracle cases](../python/tests/test_oracle.py), [generated differential integration](../python/tests/test_differential.py) |
| What survives a crash, and when is success acknowledged? | [journal.cpp](../cpp/src/journal.cpp), [main.cpp](../cpp/src/main.cpp), [native design notes](../cpp/README.md) | [Real crash/restart, corruption and lock tests](../python/tests/test_native_recovery.py), [HTTP commit-without-response test](../python/tests/test_http_integration.py) |
| Who owns queued and already-dispatched work after timeout? | [Broker.java](../java/src/matchledger/Broker.java), [NativeProcess.java](../java/src/matchledger/NativeProcess.java) | [Controlled fake-transport races](../java/test/matchledger/GatewayTests.java), [real process/HTTP checks](../python/tests/test_http_integration.py) |
| Are malformed requests rejected before state changes? | [Gateway.java](../java/src/matchledger/Gateway.java), [Command.java](../java/src/matchledger/Command.java), [Json.java](../java/src/matchledger/Json.java) | [Java parser/DTO cases](../java/test/matchledger/GatewayTests.java), [real HTTP byte/schema cases](../python/tests/test_http_integration.py) |
| Is the oracle independent, and can a failure be replayed? | [oracle.py](../python/matchledger_tools/oracle.py), [generate.py](../python/matchledger_tools/generate.py), [differential.py](../python/matchledger_tools/differential.py) | [Oracle unit tests](../python/tests/test_oracle.py), [differential integration](../python/tests/test_differential.py) |
| What exactly do the performance numbers measure? | [benchmark_main.cpp](../cpp/tests/benchmark_main.cpp), [benchmark.py](../python/matchledger_tools/benchmark.py), [http_benchmark.py](../python/matchledger_tools/http_benchmark.py) | Raw observations, correctness gates, binary/runtime metadata, and each report's explicit timing inclusions/exclusions |

From the project root, run the repository's full checks with:

```bash
python3 scripts/check.py
```

`python3 scripts/check.py --sanitizers` additionally builds and runs the native
address/undefined-behavior checks. On hosts where tracing prevents LeakSanitizer,
the explicit `--no-leak-check` option disables only that unavailable check; record
the limitation when reporting results. This does not execute any upstream tests.
