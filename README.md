# MatchLedger

**A durable C++ matching engine, a Java HTTP gateway, and an independent Python verifier.**

[![MatchLedger checks](https://github.com/FurkanT06/matchledger/actions/workflows/matchledger.yml/badge.svg)](https://github.com/FurkanT06/matchledger/actions/workflows/matchledger.yml)

MatchLedger handles one synthetic order book with price/time priority, partial fills, cancellation, GTC/IOC orders, and stable request receipts. Its central question is practical: **what should a client do when a request might have committed, but its response never arrived?**

The project makes that boundary observable. A repeat of the same request returns its original outcome; a changed command with the same identity is rejected. An actual process-crash demonstration shows recovery after journal sync and before acknowledgment. This is a bounded local systems project using synthetic orders.

[Verification evidence](docs/VERIFICATION.md) · [Source review](docs/SOURCE_REVIEW.md) · [Interview walkthrough](docs/INTERVIEW_GUIDE.md) · [Résumé entry](docs/RESUME.md)

## Run the complete project

Use Linux or WSL, Python 3.11+, a Java 21 JDK, and a C++20 compiler available as `g++`. No third-party runtime packages, package registry, database server, or API key is required. Local validation used GCC 14; the workflow records its compiler and runtime versions.

Clone the standalone repository, then run the checks and demonstration:

```sh
git clone https://github.com/FurkanT06/matchledger.git
cd matchledger
python3 scripts/check.py
python3 scripts/demo.py
python3 scripts/serve.py --port 8080
```

`check.py` builds C++ and Java, then runs all language and integration suites. The demo starts disposable Java/C++ processes, performs real HTTP requests, exercises recovery, verifies the results, and cleans up. `serve.py` keeps a persistent journal at `data/matchledger.journal` and binds `127.0.0.1:8080`. Stop it with Ctrl+C; restart with the same path to recover.

For a build without running tests, use `python3 scripts/build.py`. To choose another compiler, set `MATCHLEDGER_CXX`. Windows-native builds and macOS are not part of the recorded validation. Some Java 21 runtime images retain the compiler but omit `--release` metadata; the build records its explicit Java 21 source/target fallback when needed.

### Try a real request

In another terminal while the server is running:

```sh
curl -s http://127.0.0.1:8080/health
curl -s http://127.0.0.1:8080/v1/orders \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"sell-1","order_id":"maker-1","side":"SELL","price":100,"quantity":5,"time_in_force":"GTC"}'
curl -s http://127.0.0.1:8080/v1/orders \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"buy-1","order_id":"taker-1","side":"BUY","price":100,"quantity":3,"time_in_force":"IOC"}'
curl -s 'http://127.0.0.1:8080/v1/book?depth=10'
```

The buy fills 3 at the resting seller's price of 100; 2 remain offered. Repeat the exact buy request to receive `replayed:true` with the original trade, without another fill. Changing its quantity while retaining `request_id:"buy-1"` returns HTTP 409 `REQUEST_CONFLICT`.

## Three substantive language roles

| Component | Implementation | Evidence to inspect |
| --- | --- | --- |
| C++20 core | Ordered price levels, FIFO lists, stable cancellation handles, integer accounting, request receipts, RAII journal and recovery | [Engine](cpp/src/engine.cpp), [journal](cpp/src/journal.cpp), [native design](cpp/README.md) |
| Java 21 gateway | Strict JSON/UTF-8 contracts, bounded admission and queue, monotonic deadlines, one native transport owner, health and metrics | [Broker](java/src/matchledger/Broker.java), [HTTP boundary](java/src/matchledger/Gateway.java), [Java design](java/README.md) |
| Python verification | Independent list/scanning engine, reproducible histories, exact response/state comparisons, replayable failures, finite reduction, real measurements | [Reference model](python/matchledger_tools/oracle.py), [differential runner](python/matchledger_tools/differential.py), [integration tests](python/tests/) |

```mermaid
flowchart TD
    Client["HTTP client"] --> Java["Java validation and bounded scheduling"]
    Java --> Core["C++ single writer and matching state"]
    Core -->|"append and sync before apply"| Journal["Versioned command journal"]
    Journal -->|"validated replay"| Core
    Checks["Python generated and integration checks"] --> Java
    Checks --> Core
    Checks --> Model["Independent list-based reference"]
```

The Python model computes expected outcomes without importing C++ or Java matching code. The production core does not call Python. Java owns HTTP behavior; C++ owns authoritative order state and persistence. [Architecture decisions](docs/ARCHITECTURE.md) explain this split and its costs.

## The failure case worth demonstrating

`python3 scripts/demo.py --output build/my-demo.json` produces an observed trace:

1. Three sellers offer 4 at 100, 7 at 100, and 8 at 105.
2. A buy for 13 at limit 105 executes 4, then 7, then 2: better price first and FIFO within a price.
3. Cancelling the remaining 6 preserves `32 submitted = 2 × 13 matched + 6 cancelled`.
4. Exact retry and conflicting retry have different results and neither changes the completed state.
5. A separate test-only native process exits after syncing a crossing order, before applying/responding. Java returns an unknown outcome. Restart reconstructs that order; the same-ID retry returns the original receipt and the trade count remains one.

The production executable cannot activate the fault hooks. The [recorded demo trace](docs/demo-observed.json) is from actual subprocesses and HTTP calls. A process-crash test does not establish arbitrary physical power-loss safety.

## Verification and measurements

The recorded local suite passes **19 C++ test groups / 168 explicit checks**, **13 Java test groups / 165 explicit checks**, and **35 Python test cases**. These are separate reporting units, not one inflated test count.

The Python suite includes **12 seeded histories of 1,000 commands**, comparing every command response and complete state with the independent reference. Native tests also check 5,000 generated operations against internal invariants. Actual process/HTTP tests cover concurrent identical requests, reconstructable concurrent ordering, malformed input, crash boundaries, writer locking, torn tails, complete corruption, and restart.

```sh
python3 scripts/check.py --sanitizers
```

This adds AddressSanitizer and UndefinedBehaviorSanitizer runs, with leak detection enabled by default. On tracing hosts where LeakSanitizer explicitly cannot operate, `--no-leak-check` disables only that check; the recorded local run used this option. CI uses the default. See [verification](docs/VERIFICATION.md) for exact environments and observed CI status.

Measurements deliberately have different boundaries:

| Report | What its timing covers |
| --- | --- |
| [Native and pipe measurements](docs/native-benchmark.md) / [raw JSON](docs/native-benchmark.json) | Native parsing/matching/receipt/result work, and separately sequential Python-to-native round trips; no journal or HTTP |
| [Durable HTTP measurements](docs/http-benchmark.md) / [raw JSON](docs/http-benchmark.json) | Actual Python HTTP client, loopback connections, Java queue, native transport, matching, and `fsync` for new recorded mutations |

Both harnesses verify correctness before accepting results. The HTTP harness also restarts each journal and verifies both state and an original retry. Raw observations, fixed seeds, operation mix, runtime metadata, and scope are retained. These are local synthetic measurements; the project makes no production-capacity or latency-SLA claim. [Reproduction commands](docs/VERIFICATION.md#reproduce-measurements) use new output paths.

## Boundaries and tradeoffs

- One instrument, one writer, 4,096 active orders, and 100,000 recorded mutation identities. At the active limit, GTC additions reject before matching; IOC and cancellation can still proceed subject to the request limit.
- New recordable commands are appended and synced before application and response. Exact retries, conflicts, invalid inputs, and reads do not append. Valid new business rejections do append, so their retries remain stable.
- A deadline before dispatch means the command was not submitted. A deadline after dispatch means the outcome may be unknown; the native worker retains ownership until it consumes the result or closes the failed transport.
- Recovery repairs only a bounded unterminated final frame. Complete corruption, an invalid/empty established header, or a sequence gap fails startup.
- The service uses a cooperating local POSIX filesystem and advisory writer lock. It has no replication, snapshots, compaction, authentication, public hosting, real exchange connection, or multi-instrument support. Health reports child availability, not a watchdog against a live but stalled process.

See the [API and protocol contract](docs/API.md), [C++ persistence detail](cpp/README.md), and [Java deadline scope](java/README.md).

## Provenance and résumé use

This original implementation was created with AI assistance after reviewing eight pinned public repositories. [The source review](docs/SOURCE_REVIEW.md) identifies the exact files, licenses, design lessons, and limits of that review. Upstream code was not copied and upstream test suites were not executed.

This standalone repository was extracted from the MatchLedger directory in `FurkanT06/engineering-lab`. The [verification report](docs/VERIFICATION.md) distinguishes preserved measurements and historical upstream runs from checks performed on this standalone layout. Public source availability does not grant an open-source license; no license grant has been added during the extraction.

The repository supplies inspectable implementation and evidence. Personal proficiency is demonstrated by explaining, modifying, and debugging it. The [interview guide](docs/INTERVIEW_GUIDE.md) and [conservative résumé entry](docs/RESUME.md) make that next step concrete. No hiring outcome, external users, production deployment, or independent human authorship is claimed.
