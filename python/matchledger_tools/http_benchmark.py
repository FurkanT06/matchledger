"""Measure verified, sequential real HTTP requests with the durable native engine.

This measures a Python client, loopback TCP, the Java gateway, native pipes,
matching, JSON and fsync for newly recorded requests. It is not a load test,
an exchange latency claim, or an in-memory matching-core benchmark.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

from .differential import canonical, first_difference
from .generate import generate_commands
from .oracle import ReferenceEngine, parse_command
from .runtime import Gateway, ROOT, mutation_request


def workload(seed, count):
    generated, metadata = generate_commands(seed, min(50000, count * 2 + 100))
    commands = []
    for line in generated:
        parsed = parse_command(line)
        if parsed is not None and parsed[0] in {"ADD", "CANCEL"}:
            commands.append(line)
        if len(commands) == count:
            break
    if len(commands) != count:
        raise ValueError("The generator did not supply enough valid HTTP mutations")
    return commands, {
        "seed": seed, "generator_version": metadata["generator_version"],
        "filter": "Only syntactically valid ADD/CANCEL commands; generated reads/malformed lines excluded.",
        "commands_sha256": hashlib.sha256(("\n".join(commands) + "\n").encode()).hexdigest(),
        "verbs": dict(Counter(line.split("\t")[0] for line in commands)),
        "synthetic": True,
    }


def expected_status(result):
    if result["ok"]:
        return 200
    return 404 if result["code"] in {"UNKNOWN_ORDER", "ORDER_NOT_ACTIVE"} else 409


def verified_request(gateway, command, expected):
    started = time.perf_counter_ns()
    status, actual, _ = mutation_request(gateway, command)
    elapsed = time.perf_counter_ns() - started
    difference = first_difference(expected, actual)
    if status != expected_status(expected) or difference:
        raise RuntimeError(f"HTTP correctness gate failed: status={status}, expected={expected_status(expected)}, difference={difference}")
    return elapsed


def percentile(samples, percent):
    """Nearest-rank percentile, without interpolation or confidence claims."""
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(len(ordered) * percent / 100) - 1)]


def read_state(gateway):
    status_stats, stats, _ = gateway.get("/v1/stats")
    status_book, book, _ = gateway.get("/v1/book?depth=100")
    if status_stats != 200 or status_book != 200:
        raise RuntimeError("HTTP state verification did not return successful status codes")
    return stats, book


def measure(*, seed=20261130, requests=1000, warmup=200, trials=3):
    if not (100 <= requests <= 10000 and 0 <= warmup <= 2000 and 1 <= trials <= 10):
        raise ValueError("requests must be 100..10000, warmup 0..2000, trials 1..10")
    commands, metadata = workload(seed, requests + warmup)
    reference = ReferenceEngine()
    expected = []
    warmup_stats = reference.handle("STATS")
    for index, command in enumerate(commands):
        expected.append(reference.handle(command))
        reference.check_invariants()
        if index + 1 == warmup:
            warmup_stats = reference.handle("STATS")
    final_stats, final_book = reference.handle("STATS"), reference.handle("BOOK\t100")
    measured_outcomes = expected[warmup:]
    results = []
    with tempfile.TemporaryDirectory(prefix="matchledger-benchmark-") as directory:
        for trial in range(trials):
            journal = Path(directory) / f"trial-{trial}.journal"
            with Gateway(journal, timeout_ms=30000) as gateway:
                for command, outcome in zip(commands[:warmup], expected[:warmup]):
                    verified_request(gateway, command, outcome)
                samples = []
                started = time.perf_counter_ns()
                for command, outcome in zip(commands[warmup:], measured_outcomes):
                    samples.append(verified_request(gateway, command, outcome))
                wall = time.perf_counter_ns() - started
                actual_stats, actual_book = read_state(gateway)
                if first_difference(final_stats, actual_stats) or first_difference(final_book, actual_book):
                    raise RuntimeError("Final durable HTTP state differs from the independent reference")
                metrics = gateway.get("/metrics")[1]
            journal_bytes = journal.stat().st_size
            # The measured writes must also reconstruct identically after restart.
            with Gateway(journal, timeout_ms=30000) as recovered:
                actual_stats, actual_book = read_state(recovered)
                if first_difference(final_stats, actual_stats):
                    raise RuntimeError("Restarted durable HTTP stats differ from the independent reference")
                if first_difference(final_book, actual_book):
                    raise RuntimeError("Restarted durable HTTP book differs from the independent reference")
                recovered_records = recovered.health.get("native", {}).get("recovered_records")
                if type(recovered_records) is not int or recovered_records != final_stats["sequence"]:
                    raise RuntimeError("Restart did not report the expected number of recovered journal records")
                verified_request(recovered, commands[0], {**expected[0], "replayed": True})
                if read_state(recovered) != (final_stats, final_book):
                    raise RuntimeError("Retry after restart altered committed state")
            results.append({
                "trial": trial + 1, "requests": requests, "latency_ns": samples,
                "latency_median_ns": statistics.median(samples),
                "latency_p95_ns": percentile(samples, 95), "latency_p99_ns": percentile(samples, 99) if requests >= 1000 else None,
                "client_request_total_ns": sum(samples),
                "verified_loop_elapsed_ns": wall,
                "verified_loop_requests_per_second": requests / (wall / 1e9),
                "journal_bytes_after_warmup_and_measurement": journal_bytes,
                "restart_verified": True, "retry_after_restart_verified": True, "recovered_records": recovered_records,
                "gateway_metrics_after_measurement": metrics,
            })
    information = json.loads((ROOT / "build/build-info.json").read_text())
    # Keep published metadata portable; absolute workspace paths add no evidence.
    information = json.loads(json.dumps(information).replace(str(ROOT), "."))
    return {
        "format_version": 1, "passed": True, "measured_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
        "mode": "sequential-client-loopback-http-durable", "synthetic": True,
        "measurement_scope": "Python JSON/client + new loopback TCP connection per request + Java admission/queue + native pipes + matching/result encoding + journal fsync on each new recorded mutation. No batching.",
        "not_measured": "Concurrent capacity, saturated throughput, network clients, physical power loss, or production financial workloads.",
        "environment": {"python": platform.python_version(), "platform": platform.platform(), "build": information,
                        "storage": "Temporary directory on this runner; underlying physical storage and cache behavior uncontrolled."},
        "warmup_requests_per_trial": warmup, "measured_requests_per_trial": requests,
        "trials": results, "workload": metadata,
        "measured_response_codes": dict(sorted(Counter(r["code"] for r in measured_outcomes).items())),
        "measured_exact_retries": sum(r["replayed"] for r in measured_outcomes),
        "new_journal_records_per_trial": final_stats["sequence"] - warmup_stats["sequence"],
        "final_stats_including_warmup": final_stats,
        "expected_final_book_sha256": hashlib.sha256(canonical(final_book).encode()).hexdigest(),
        "correctness": "Every HTTP outcome and status checked against independent Python reference, final book/stats checked, recovered record count and book/stats checked after actual restart, and an original receipt retried without state change for each trial.",
        "percentiles": "Per-trial nearest-rank; p99 omitted below 1000 requests. Exploratory samples, no confidence interval or cross-machine comparison.",
    }


def markdown(report):
    lines = ["# Durable HTTP measurement", "", f"Measured: {report['measured_at']}", "",
             report["measurement_scope"], "", report["not_measured"], "",
             f"Each trial used {report['warmup_requests_per_trial']} warmup requests and {report['measured_requests_per_trial']} measured requests against a fresh journal. The same seeded synthetic workload was used in each trial.", "",
             "| Trial | Median (ms) | p95 (ms) | p99 (ms) | Verified client loop (requests/s) | Restart checked |",
             "| --- | ---: | ---: | ---: | ---: | --- |"]
    for trial in report["trials"]:
        p99 = f"{trial['latency_p99_ns']/1e6:.3f}" if trial["latency_p99_ns"] is not None else "omitted"
        lines.append(f"| {trial['trial']} | {trial['latency_median_ns']/1e6:.3f} | {trial['latency_p95_ns']/1e6:.3f} | {p99} | {trial['verified_loop_requests_per_second']:.1f} | yes |")
    lines += ["", f"New synced records during each measured window: {report['new_journal_records_per_trial']}. Exact replay responses: {report['measured_exact_retries']}. Other requests include new business rejections and conflicting retries; not every HTTP call appends a record.",
              "", "Raw per-request observations, workload identity, status mix, compiler/runtime information and final accounting are in the sibling JSON file.",
              "", report["correctness"], "", report["percentiles"], "",
              "These values describe this runner and this client workload. They are not sustained-capacity, production-latency, or hiring claims.", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--warmup", type=int, default=200)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--output", required=True, help="New JSON destination; also creates a Markdown sibling")
    args = parser.parse_args(argv)
    destination = Path(args.output)
    summary = destination.with_suffix(".md")
    try:
        if destination.suffix != ".json" or destination.exists() or summary.exists():
            raise ValueError("Choose a new .json output path with no existing .md sibling")
        report = measure(seed=args.seed, requests=args.requests, warmup=args.warmup, trials=args.trials)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
        with summary.open("x", encoding="utf-8") as stream:
            stream.write(markdown(report))
        print(json.dumps({"passed": True, "json": str(destination), "markdown": str(summary),
                          "trials": args.trials, "requests_per_trial": args.requests}, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
