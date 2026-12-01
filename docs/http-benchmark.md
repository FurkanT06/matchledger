# Durable HTTP measurement

Measured: 2026-11-30T23:05:54.507788-05:00

Python JSON/client + new loopback TCP connection per request + Java admission/queue + native pipes + matching/result encoding + journal fsync on each new recorded mutation. No batching.

Outside this measurement: concurrent capacity, saturated throughput, network clients, physical power loss, or production financial workloads.

Each trial used 200 warmup requests and 1000 measured requests against a fresh journal. The same seeded synthetic workload was used in each trial.

| Trial | Median (ms) | p95 (ms) | p99 (ms) | Verified client loop (requests/s) | Restart checked |
| --- | ---: | ---: | ---: | ---: | --- |
| 1 | 0.906 | 2.418 | 4.878 | 905.9 | yes |
| 2 | 0.792 | 2.177 | 4.618 | 1036.1 | yes |
| 3 | 0.754 | 1.570 | 4.038 | 1112.4 | yes |

New synced records during each measured window: 805. Exact replay responses: 117. Other requests include new business rejections and conflicting retries; not every HTTP call appends a record.

Raw per-request observations, workload identity, status mix, compiler/runtime information and final accounting are in the sibling JSON file.

Every HTTP outcome and status checked against independent Python reference, final book/stats checked, recovered record count and book/stats checked after actual restart, and an original receipt retried without state change for each trial.

Per-trial nearest-rank; p99 omitted below 1000 requests. Exploratory samples, no confidence interval or cross-machine comparison.

These values describe this runner and this client workload. They are not sustained-capacity, production-latency, or hiring claims.
