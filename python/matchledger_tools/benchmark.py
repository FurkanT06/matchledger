"""Measure actual native memory execution and sequential pipe round trips.

Correctness is checked against the independent reference before timing.
These are synthetic local measurements, not durable HTTP or exchange latency.
Native timings come from the separately compiled C++ benchmark executable;
protocol timings come from real subprocess exchanges measured here.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

from .differential import (DifferentialFailure, NativeProcess, fingerprint,
                           first_difference, strict_json, verify_commands)
from .generate import generate_commands
from .oracle import ReferenceEngine


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _positive_seconds(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _runtime():
    cpu = platform.processor() or "not reported"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu = line.partition(":")[2].strip()
                break
    except OSError:
        pass
    return {
        "python": platform.python_version(), "python_implementation": platform.python_implementation(),
        "system": platform.system(), "release": platform.release(), "machine": platform.machine(),
        "cpu": cpu, "logical_cpu_count": os.cpu_count(),
        "python_timer": "time.perf_counter_ns",
        "python_timer_resolution_seconds": time.get_clock_info("perf_counter").resolution,
        "environment_note": "Shared local machine; CPU affinity and frequency are not controlled by this harness.",
    }


def _sample_summary(samples, commands):
    _require(bool(samples) and all(_positive_seconds(value) for value in samples),
             "Measured elapsed observations must be finite and positive")
    return {
        "minimum_seconds": min(samples), "median_seconds": statistics.median(samples),
        "maximum_seconds": max(samples),
        "commands_per_second_each_trial": [commands / elapsed for elapsed in samples],
        "median_commands_per_second": statistics.median(commands / elapsed for elapsed in samples),
    }


def _measure_native(executable, command_file, commands, trials, expected_state, timeout):
    # Capture rather than stream so accidental diagnostic output on stdout is
    # rejected by strict_json instead of being mistaken for benchmark data.
    result = subprocess.run([str(Path(executable).resolve()), str(command_file), str(trials)],
                            capture_output=True, text=True, encoding="utf-8", errors="strict",
                            timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(f"Native benchmark failed ({result.returncode}): {result.stderr[-2000:]}")
    _require(len(result.stdout) <= 4 * 1024 * 1024, "Native benchmark output exceeds 4 MiB")
    measured = strict_json(result.stdout)
    _require(isinstance(measured, dict), "Native benchmark must emit one JSON object")
    _require(measured.get("mode") == "memory", "Unexpected native benchmark mode")
    _require(type(measured.get("commands")) is int and measured["commands"] == len(commands),
             "Native benchmark command count differs from the supplied corpus")
    _require(type(measured.get("trials")) is int and measured["trials"] == trials,
             "Native benchmark measured-trial count differs")
    samples = measured.get("samples_seconds")
    _require(isinstance(samples, list) and len(samples) == trials,
             "Native benchmark must include every raw trial duration")
    _require(_positive_seconds(measured.get("warmup_seconds")), "Native benchmark omitted its warmup")
    _require(measured.get("cpp_standard") == 20 and isinstance(measured.get("compiler"), str),
             "Native benchmark omitted compiler/language metadata")
    _require(type(measured.get("response_bytes")) is int and measured["response_bytes"] > 0,
             "Native benchmark must consume generated response bytes")
    _require(isinstance(measured.get("response_checksum"), str)
             and measured["response_checksum"].isascii() and measured["response_checksum"].isdigit(),
             "Native response checksum must be a decimal string")
    difference = first_difference(expected_state, measured.get("final_state"))
    if difference:
        raise RuntimeError(f"Native benchmark final state disagrees with the independent oracle: {difference}")
    measured.pop("final_state")
    measured.update({
        "label": "Native in-memory parsing, matching, receipts and JSON construction",
        "mode": "native_memory", "warmups": 1,
        "summary": _sample_summary(samples, len(commands)),
        "final_state_sha256": fingerprint(expected_state), "independent_final_state_verified": True,
        "binary_sha256": _file_hash(executable),
        "scope_note": "No pipes, journal writes, fsync, HTTP, or Python work inside the native timer. Final state checking is outside the timer.",
    })
    return measured


def _measure_protocol(engine, commands, expected_responses, expected_state, trials, timeout):
    samples, raw_latencies = [], []
    warmup_seconds = None
    for trial in range(trials + 1):
        latencies = []
        # Startup/handshake and shutdown are outside all per-command timings.
        with NativeProcess(engine, timeout=timeout, check_invariants=False) as native:
            for index, command in enumerate(commands):
                started = time.perf_counter_ns()
                actual = native.exchange(command)
                elapsed_ns = time.perf_counter_ns() - started
                # The timed call includes UTF-8 encode/decode and strict JSON
                # parsing, but never computes its own expected outcome.
                difference = first_difference(expected_responses[index], actual)
                if difference:
                    raise RuntimeError(f"Protocol trial {trial}, command {index}: {difference}")
                _require(elapsed_ns > 0, "Protocol timer produced a non-positive observation")
                latencies.append(elapsed_ns)
            difference = first_difference(expected_state, native.exchange("STATE"))
            if difference:
                raise RuntimeError(f"Protocol trial {trial} final state: {difference}")
        elapsed = sum(latencies) / 1_000_000_000
        if trial == 0:
            warmup_seconds = elapsed
        else:
            samples.append(elapsed)
            raw_latencies.append(latencies)
    return {
        "label": "Sequential Python-to-native pipe round trips in memory mode",
        "mode": "native_protocol_memory", "commands": len(commands), "trials": trials, "warmups": 1,
        "concurrency": 1, "invariant_checks_inside_timing": False,
        "warmup_seconds": warmup_seconds, "samples_seconds": samples,
        "per_command_nanoseconds_by_trial": raw_latencies,
        "summary": _sample_summary(samples, len(commands)),
        "duration_definition": "Sum of measured individual command round trips; inter-command Python comparisons are excluded.",
        "includes": ["Python input encoding", "stdin/stdout pipes and process scheduling",
                     "native parsing, engine work and response serialization", "Python strict JSON parsing"],
        "excludes": ["process startup and handshake", "oracle computation and response comparisons",
                     "final STATE check", "process shutdown", "journal/fsync", "HTTP"],
        "tail_latency_note": "No tail percentile claim; all raw per-command observations are retained.",
        "final_state_sha256": fingerprint(expected_state), "independent_responses_verified_each_trial": True,
        "binary_sha256": _file_hash(engine),
    }


def run_benchmark(engine, native_benchmark, *, seed=20261130, steps=5000,
                  protocol_steps=1000, trials=3, timeout=5.0, native_timeout=60.0):
    """Return raw measurements only after actual subprocesses pass correctness."""
    _require(type(trials) is int and 1 <= trials <= 9, "trials must be between 1 and 9")
    _require(type(protocol_steps) is int and 1 <= protocol_steps <= steps,
             "protocol_steps must be between 1 and steps")
    _require(type(native_timeout) in (int, float) and math.isfinite(native_timeout)
             and 0 < native_timeout <= 60, "native_timeout must be between 0 and 60 seconds")
    commands, metadata = generate_commands(seed=seed, steps=steps)
    # Use the real CLI path with expensive invariants enabled here. This
    # validates every response, plus full states at regular intervals, before
    # the cheaper timing path can produce a performance report.
    verified = verify_commands(engine, commands, seed=seed, state_every=25, timeout=timeout)
    oracle, protocol_responses = ReferenceEngine(), []
    for command in commands[:protocol_steps]:
        protocol_responses.append(oracle.handle(command))
    protocol_state = oracle.state()
    with tempfile.TemporaryDirectory(prefix="matchledger-benchmark-") as directory:
        command_file = Path(directory) / "commands.tsv"
        command_file.write_text("\n".join(commands) + "\n", encoding="utf-8", newline="")
        native = _measure_native(native_benchmark, command_file, commands, trials,
                                 verified["final_state"], native_timeout)
    protocol = _measure_protocol(engine, commands[:protocol_steps], protocol_responses,
                                 protocol_state, trials, timeout)
    protocol["workload_prefix_commands"] = protocol_steps
    protocol["workload_verbs"] = dict(sorted(Counter(c.split("\t")[0] or "empty"
                                                   for c in commands[:protocol_steps]).items()))
    protocol["workload_sha256"] = hashlib.sha256(("\n".join(commands[:protocol_steps]) + "\n").encode("utf-8")).hexdigest()
    verified.pop("final_state")
    return {
        "format_version": 1, "synthetic": True, "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "Reproducible local engineering measurements; no production capacity or hiring claim.",
        "runtime": _runtime(), "workload": metadata, "correctness": verified,
        "native_memory": native, "protocol_memory": protocol,
        "limitations": [
            "One synthetic instrument and one fixed seeded mixed workload; generated rejected commands and reads count as commands.",
            "One warmup and a finite number of measured runs; shared-machine noise is not controlled.",
            "Native and protocol modes have different timing boundaries and may use different corpus lengths; they are not a speedup comparison.",
            "Memory measurements exclude durability and HTTP. Use the separate durable HTTP harness for that mode.",
            "This harness does not establish saturation capacity, remote network latency, power-loss safety, or real exchange behavior.",
        ],
    }


def _markdown(report):
    workload, native, protocol = report["workload"], report["native_memory"], report["protocol_memory"]
    runtime, verified = report["runtime"], report["correctness"]
    rows = []
    for label, mode in (("Native memory", native), ("Sequential pipe round trip", protocol)):
        summary = mode["summary"]
        rows.append(f"| {label} | {mode['commands']:,} | {mode['trials']} | "
                    f"{summary['median_seconds'] * 1000:.3f} | {summary['median_commands_per_second']:,.0f} |")
    lines = [
        "# MatchLedger local benchmark", "", f"Measured: {report['measured_at_utc']}", "",
        "Synthetic data, one instrument. Commands include accepted operations, business rejections, retries, invalid inputs and reads.", "",
        "## Measurements", "",
        "| Mode | Commands per run | Measured trials | Median measured duration (ms) | Median commands/s |",
        "| --- | ---: | ---: | ---: | ---: |", *rows, "",
        "Each mode runs one untallied warmup before measured trials. The JSON sibling preserves raw elapsed observations and individual protocol round trips. No tail percentile or speedup claim is made.", "",
        "Native memory includes C++ command parsing, matching/idempotency, response JSON construction and response consumption. It excludes input-file reading, pipes, Python, final state checking, HTTP and fsync.", "",
        "Pipe round trips include Python encoding/strict JSON parsing, both pipes, scheduling and native command processing. Their measured duration is the sum of individual exchanges; independent comparisons between exchanges, startup, shutdown and final-state checking are excluded. It uses the stated prefix of the same seeded workload.", "",
        "## Correctness gate", "",
        f"Before timing, every one of {verified['commands']:,} responses was compared with the independent list/scanning Python model, with {verified['state_checks']:,} full-state comparisons and native invariants enabled. Native and oracle canonical response hashes match: `{verified['oracle_response_sha256']}`.", "",
        "Each native benchmark trial checks its final state and response checksum against the warmup. This harness also compares the returned native state with the independent oracle, and compares every response and final state in every protocol trial independently.", "",
        "## Reproduction context", "",
        f"- Seed: `{workload['seed']}`; generator: `{workload['generator_version']}`.",
        f"- Corpus SHA-256: `{workload['commands_sha256']}`.",
        f"- Workload categories: `{json.dumps(workload['categories'], sort_keys=True)}`.",
        f"- Python: {runtime['python_implementation']} {runtime['python']}; C++ standard: {native['cpp_standard']}; compiler: `{native['compiler']}`.",
        f"- System: {runtime['system']} {runtime['release']} {runtime['machine']}; CPU: {runtime['cpu']}; logical CPUs: {runtime['logical_cpu_count']}.",
        f"- Native benchmark binary SHA-256: `{native['binary_sha256']}`.",
        f"- Protocol executable SHA-256: `{protocol['binary_sha256']}`.", "",
        "## Limits", "", *[f"- {item}" for item in report["limitations"]], "",
    ]
    return "\n".join(lines)


def save_benchmark(path, report):
    destination = Path(path)
    _require(destination.suffix.lower() == ".json", "Benchmark output must have a .json suffix")
    markdown = destination.with_suffix(".md")
    _require(not destination.exists() and not markdown.exists(), "Benchmark output/sibling already exists; choose a new destination")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    with markdown.open("x", encoding="utf-8") as stream:
        stream.write(_markdown(report))
    return str(destination), str(markdown)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--native-benchmark", "--native-bench", dest="native_benchmark", required=True)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--steps", type=int, default=5000)
    parser.add_argument("--protocol-steps", type=int, help="Prefix measured through pipes; default min(1000, steps)")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=5.0, help="Per native-protocol reply deadline in seconds")
    parser.add_argument("--native-timeout", type=float, default=60.0, help="Total native benchmark subprocess deadline")
    parser.add_argument("--output", required=True, help="New .json report path; .md sibling is also created")
    args = parser.parse_args(argv)
    try:
        destination = Path(args.output)
        _require(destination.suffix.lower() == ".json", "Benchmark output must have a .json suffix")
        _require(not destination.exists() and not destination.with_suffix(".md").exists(),
                 "Benchmark output/sibling already exists; choose a new destination")
        report = run_benchmark(args.engine, args.native_benchmark, seed=args.seed, steps=args.steps,
                               protocol_steps=min(1000, args.steps) if args.protocol_steps is None else args.protocol_steps,
                               trials=args.trials, timeout=args.timeout, native_timeout=args.native_timeout)
        saved, markdown = save_benchmark(args.output, report)
        print(json.dumps({"passed": True, "json": saved, "markdown": markdown,
                          "native_memory": report["native_memory"]["summary"],
                          "protocol_memory": report["protocol_memory"]["summary"]}, sort_keys=True))
        return 0
    except DifferentialFailure as exc:
        print(json.dumps({"passed": False, "stage": "correctness", "failure": exc.report}), file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"passed": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
