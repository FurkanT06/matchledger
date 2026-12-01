# MatchLedger local benchmark

Measured: 2026-12-01T04:04:14.429431+00:00

Synthetic data, one instrument. Commands include accepted operations, business rejections, retries, invalid inputs and reads.

## Measurements

| Mode | Commands per run | Measured trials | Median measured duration (ms) | Median commands/s |
| --- | ---: | ---: | ---: | ---: |
| Native memory | 50,000 | 5 | 70.844 | 705,779 |
| Sequential pipe round trip | 1,000 | 5 | 25.520 | 39,186 |

Each mode runs one untallied warmup before measured trials. The JSON sibling preserves raw elapsed observations and individual protocol round trips. No tail percentile or speedup claim is made.

Native memory includes C++ command parsing, matching/idempotency, response JSON construction and response consumption. It excludes input-file reading, pipes, Python, final state checking, HTTP and fsync.

Pipe round trips include Python encoding/strict JSON parsing, both pipes, scheduling and native command processing. Their measured duration is the sum of individual exchanges; independent comparisons between exchanges, startup, shutdown and final-state checking are excluded. It uses the stated prefix of the same seeded workload.

## Correctness gate

Before timing, every one of 50,000 responses was compared with the independent list/scanning Python model, with 2,001 full-state comparisons and native invariants enabled. Native and oracle canonical response hashes match: `e98e6c47f073804624c4006ec3a62823f5e66c4b8d3c303c8371348b20ee6295`.

Each native benchmark trial checks its final state and response checksum against the warmup. This harness also compares the returned native state with the independent oracle, and compares every response and final state in every protocol trial independently.

## Reproduction context

- Seed: `20261130`; generator: `1.0.0`.
- Corpus SHA-256: `a4790067872483ffed2db39b6110ef08020f7790f4091c9d50f47907548809db`.
- Workload categories: `{"add": 26532, "cancel": 8090, "conflicting_retry": 3051, "exact_retry": 5075, "invalid": 2508, "read": 3055, "reused_order_id": 1689}`.
- Python: CPython 3.12.14; C++ standard: 20; compiler: `14.2.0`.
- System: Linux 6.18.64 x86_64; CPU: AMD EPYC 9V74 80-Core Processor; logical CPUs: 9.
- Native benchmark binary SHA-256: `068535fb87af3baf812ba5162dae5a47889ccef4fbadb60a0af50114effa2e13`.
- Protocol executable SHA-256: `e5d1612435a3b8fb934852e90f18cd7eaf8bb93fb606bf875b559aefb38f0939`.

## Limits

- One synthetic instrument and one fixed seeded mixed workload; generated rejected commands and reads count as commands.
- One warmup and a finite number of measured runs; shared-machine noise is not controlled.
- Native and protocol modes have different timing boundaries and may use different corpus lengths; they are not a speedup comparison.
- Memory measurements exclude durability and HTTP. Use the separate durable HTTP harness for that mode.
- This harness does not establish saturation capacity, remote network latency, power-loss safety, or real exchange behavior.
