# Verification evidence

The original implementation and measurements below were recorded on **November 30, 2026 (America/New_York)** in `FurkanT06/engineering-lab`. This repository preserves that evidence after extracting MatchLedger into a standalone repository. Historical links to the private upstream repository may require access. The [standalone workflow](../.github/workflows/matchledger.yml) and [current standalone runs](https://github.com/FurkanT06/matchledger/actions/workflows/matchledger.yml) provide the new repository's CI status; the historical result below is not a claim about a new run.

This report distinguishes manually anchored reference tests, deterministic concurrency tests, actual process/HTTP tests, generated histories, sanitizer runs, and measurements. Passing a finite suite does not prove absence of all bugs.

## Standalone extraction checks — December 1, 2026

A fresh build from this repository root passed `python3 scripts/check.py`: **19 C++ groups / 168 checks**, **13 Java groups / 165 checks**, and **35 Python tests**. The Python suite compared the same 12,000 generated commands and 12,012 complete states against the independent reference. The implementation fingerprint remains `5e3962b12775c9134222dad1dd9e2ee9799b1f971bc58a96954ac814fa08d12b`; the extraction changed repository packaging, documentation, and CI paths, not implementation code.

`python3 scripts/demo.py --output build/demo-standalone.json` also passed using actual Java/C++ subprocesses and HTTP requests. The after-sync crash, restart, and same-ID retry preserved one fill. See the [captured check output](evidence/standalone-checks.log), [runtime/result metadata](evidence/standalone-local.json), and [observed demonstration trace](evidence/standalone-demo.json).

This extraction rerun used Python 3.12.14, GCC 14.2.0, and Java 21.0.13.1. It did not rerun local sanitizers or large benchmarks. Their original results below remain historical evidence. New GitHub Actions results must be read from the standalone workflow.

## Original local build and checks

The complete command exited successfully:

```sh
python3 scripts/check.py --sanitizers --no-leak-check
```

The explicit leak-check exception is explained below. [Captured output](evidence/local-checks.log) has only absolute project/runtime launcher paths normalized for portable display. [Build metadata](evidence/local-environment.json) records compiler flags, language/runtime versions, and the combined source fingerprint.

| Layer | Observed result | Meaning |
| --- | --- | --- |
| C++ release build | GCC 14.2.0, C++20, `-O2 -Wall -Wextra -Wpedantic -Werror`; successful | Native engine, journal, separate fault binary, tests, and measurement driver compile |
| C++ tests | 19 groups / 168 explicit checks passed | Hand-calculated matching, FIFO, maker prices, cancel handles, IOC, request identity, limits, CRC, journal recovery/guards |
| C++ generated invariants | 5,000 deterministic commands passed | Internal ordering, handle/index consistency, aggregates, capacity, and conservation checked after each command; not an independent oracle |
| Java build | OpenJDK/compiler 21.0.13.1, `-Xlint:all`; successful without warnings | Standard-library HTTP/JSON/broker/native transport and tests compile |
| Java tests | 13 groups / 165 explicit checks passed | Latch-controlled transport tests for queues, expiry, late replies, correlation, shutdown and permit restoration; real TCP tests with injected transport |
| Python suite | 35 tests passed | 13 reference/harness cases, 2 native differential cases, 9 real native recovery cases, 11 real HTTP/native integration cases |
| Address/undefined checks | C++ suite and 1,000-command native differential run passed | Actual ASan + UBSan instrumented binaries; leak detection explicitly disabled locally |
| Actual demonstration | Passed | Real Java HTTP → native matching, original-receipt retry, restart, and an after-sync process crash; [observed JSON trace](demo-observed.json) |

The combined SHA-256 of sorted source paths and source bytes is:

```text
5e3962b12775c9134222dad1dd9e2ee9799b1f971bc58a96954ac814fa08d12b
```

`scripts/build.py` computes it over C++, Java, Python, and build/demo scripts; documentation and generated artifacts are excluded. It is a source fingerprint, not a signed attestation. The build metadata also records the Java 21 compiler fallback: this local image retained `jdk.compiler` but omitted `--release` metadata, so it compiled against that same Java 21 platform with `--source 21 --target 21`. A full JDK uses `--release 21` normally.

### Sanitizer scope

The local tracing host prevented LeakSanitizer from operating; its diagnostic explicitly reported that it does not work under ptrace. The accepted local command therefore used `detect_leaks=0`, while retaining AddressSanitizer and UndefinedBehaviorSanitizer with fatal errors. **A successful local leak check is not claimed.**

The default `scripts/check.py --sanitizers` enables leak detection. The GitHub workflow uses that default on its Python 3.12 job. Its observed remote result is recorded separately below; local tests alone do not establish it.

## Independent generated histories

The suite's seeded histories use:

```text
0, 1, 2, 7, 42, 99, 711, 1024, 65535, 104729, 20261130, 8675309
```

Each contains 1,000 commands and compares every response and complete state, including the initial state: **12,000 command comparisons and 12,012 complete STATE comparisons per suite run**. The separately represented list/scanning reference computes the expected values. Exact JSON types are enforced, so `true` cannot silently match numeric `1`.

The histories contain both sides, GTC/IOC, partial fills, cancels, repeated request receipts, changed retries, reused order IDs, missing/terminal orders, reads, and malformed inputs. Additional native boundary cases check maximum integers, canonical number spelling, ID length, Unicode rejection and invalid depth. The trace runner saves a failing prefix and offers a finite deletion reducer; it does not claim exhaustive shrinking or proof.

Before the larger native measurement, **50,000 command responses and 2,001 complete states** were independently compared with native invariants enabled. That gate passed, including 5,075 replay responses and 18,337 resulting trades. Full-state checks were every 25 commands plus the initial state. These counts describe that separate run; overlapping seeded prefixes are not advertised as distinct unique test inputs.

The final accounting in that run was:

```text
1,335,201 submitted = 2 × 471,410 matched
                    + 29,414 cancelled + 257,259 expired + 105,708 open
```

The [raw report](native-benchmark.json) retains corpus and canonical response hashes, operation counts, final counters, and the independent comparison result.

## Real process and HTTP evidence

[Native recovery tests](../python/tests/test_native_recovery.py) execute actual binaries, use actual temporary journal files and writer locks, and restart them. Deterministic fault hooks exit the separate test build before append, after sync, or before response. Tests verify original receipts and no duplicated fills after restart. Other cases preserve complete corrupt journals on refusal, repair only incomplete final tails, detect sequence gaps despite a valid checksum, reject unrelated files, discard oversized protocol lines, and ensure fault environment variables do not affect the production binary.

[HTTP integration tests](../python/tests/test_http_integration.py) open real loopback TCP connections to Java, which owns the actual C++ child. They verify hand-calculated matching/restart, generated valid mutations, 16 concurrent same-ID requests yielding one recorded operation, and 32 concurrent distinct requests whose reported sequence reconstructs every outcome through the reference model. They also verify body byte limits including chunked encoding, strict JSON/UTF-8/schema behavior, status mapping, query bounds, headers, shutdown lock release, and after-sync crash uncertainty followed by recovered retry.

Java's deterministic queue/deadline tests use injected transports and latches so specific races can be controlled. They are valuable concurrency evidence, but are distinct from those actual native-process tests. The demonstration uses a test-only crash build; a normal HTTP request cannot enable a fault hook in the production binary.

## Measured results and limits

All workload data is synthetic. The runtime is a shared Linux x86_64 runner with uncontrolled CPU frequency, affinity, storage backing and cache effects. Short finite measurements should be read with those constraints.

| Mode | Workload and observations | Recorded result |
| --- | --- | --- |
| Native memory | 50,000 mixed commands; 1 warmup, 5 measured trials | Median measured duration 70.844 ms; median approximately 705,779 commands/s |
| Sequential native pipe | 1,000-command prefix; 1 warmup, 5 measured trials | Median sum of round trips 25.520 ms; approximately 39,186 commands/s for that timing definition |
| Durable loopback HTTP | 200 warmup + 1,000 measured mutations per trial; 3 fresh-journal trials | Per-trial median 0.754–0.906 ms, p95 1.570–2.418 ms, p99 4.038–4.878 ms |

Native memory includes parsing, matching, receipt operations, response JSON construction and checksum consumption. It excludes pipes, HTTP and durability. Pipe measurements include Python encode/decode and scheduling, while excluding inter-command correctness comparisons. Neither is a latency or capacity figure for the durable service.

The HTTP timer includes Python client construction/JSON, a new loopback TCP connection, Java admission/queue, native pipe I/O, matching/JSON, and `fsync` when a new record is written. In each measured 1,000-request window, 805 new journal records were synced and 117 exact retries were returned; other responses include conflicts and business rejections. Calling every measured request a new durable transaction would misdescribe this mix.

Each HTTP trial checks every outcome/status, final book/stats, recovered record count after restart, and replay of an original receipt without state change. The report retains all 3,000 measured request latencies and per-trial summaries. Percentiles use nearest rank; p99 is omitted for fewer than 1,000 samples. There is no confidence interval, cross-machine speedup, saturation-load result, or production SLA claim.

### Reproduce measurements

From the project directory after building, choose output paths that do not already exist:

```sh
PYTHONPATH=python python3 -m matchledger_tools.benchmark \
  --engine build/matchledger-core \
  --native-benchmark build/matchledger-native-bench \
  --seed 20261130 --steps 50000 --protocol-steps 1000 --trials 5 \
  --output build/native-benchmark-local.json

PYTHONPATH=python python3 -m matchledger_tools.http_benchmark \
  --seed 20261130 --requests 1000 --warmup 200 --trials 3 \
  --output build/http-benchmark-local.json

PYTHONPATH=python python3 -m matchledger_tools.differential \
  --engine build/matchledger-core --seed 42 --steps 1000 \
  --output build/differential-local.json
```

The harnesses create JSON and, for measurements, Markdown siblings. They reject existing destinations. A failed differential run creates a replayable failure trace and exits nonzero; `--trace FAILURE.json --reduce-attempts 40` replays and optionally reduces a semantic failure. The 50,000-command independent correctness gate can take considerably longer than the native timing interval itself.

## GitHub Actions

The [standalone workflow](../.github/workflows/matchledger.yml) builds and checks Java 21/C++20 with Python 3.11 and 3.12 on Ubuntu 24.04. The 3.12 job also runs sanitizers with leak detection enabled. Both jobs run the real demonstration and short native/HTTP measurement smoke paths, then preserve raw reports/build metadata as artifacts. These short smoke reports validate the harness, not capacity.

Action versions are pinned to exact commits. Workflow permissions are read-only, checkout does not persist credentials, and the project requires no secrets. Pushes and pull requests trigger the standalone workflow; it can also be run manually.

### Historical upstream result: passed

[MatchLedger run 46573720585](https://github.com/FurkanT06/engineering-lab/actions/runs/46573720585) completed successfully for source commit [`f49bf8dc20de178aff282996a37245c57e58650a`](https://github.com/FurkanT06/engineering-lab/commit/f49bf8dc20de178aff282996a37245c57e58650a) on November 30, 2026 (America/New_York). Both matrix jobs passed their build, language/integration suites, real crash demo, native measurement smoke path, durable HTTP measurement smoke path, and artifact upload.

| Job | Observed runtime | Result |
| --- | --- | --- |
| Java 21 / C++20 / Python 3.11 | CPython 3.11.18, Eclipse Temurin 21.0.13+2 | Passed |
| Java 21 / C++20 / Python 3.12 | CPython 3.12.16, Eclipse Temurin 21.0.13+2 | Passed, including ASan/UBSan with leak detection enabled |

The 3.12 log records `python scripts/check.py --sanitizers`, the instrumented native unit binary, the instrumented 1,000-command differential run, and successful completion. Its default environment enables `detect_leaks=1`; the local tracing-host exception was not used in CI. This resolves the local leak-check limitation for the tested CI workloads without asserting that every possible execution is leak-free.

[Machine-readable evidence](evidence/github-actions.json) records the exact head, job/step conclusions, selected log lines, runtime observations, artifact digests and expiry dates. The workflow preserves two artifacts, one per Python version, with a 14-day retention setting. The larger baseline measurements remain committed in this repository.

The pre-existing [Engineering checks](https://github.com/FurkanT06/engineering-lab/actions/runs/46573720714) and [KnownThen checks](https://github.com/FurkanT06/engineering-lab/actions/runs/46573721035) also passed on that source commit. This evidence update changes documentation only; the tested source fingerprint above remains unchanged.

## Practical limits

No upstream repository suite was executed. No public deployment, third-party users, external security audit, multi-machine recovery test, arbitrary physical power-loss experiment, or interview performance has been observed. The service remains a finite local educational implementation. [Source provenance](SOURCE_REVIEW.md), [architecture tradeoffs](ARCHITECTURE.md), and [interview questions](INTERVIEW_GUIDE.md) make those boundaries reviewable.
