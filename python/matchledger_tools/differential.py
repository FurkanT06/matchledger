"""Compare real native-process responses with an independent Python model.

Every command outcome is compared with strict JSON types. Complete state is
checked at the requested interval (default: every command), plus the final
state. Failures include a replayable input prefix, never a production-derived
oracle. Transport has bounded reads and deadlines; a hung child is not a pass.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import subprocess
import sys
import threading
import time

from .generate import generate_commands
from .oracle import ReferenceEngine


MAX_RESPONSE = 4 * 1024 * 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def strict_json(text):
    def invalid_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")
    return json.loads(text, object_pairs_hook=_unique_object, parse_constant=invalid_constant)


def first_difference(expected, actual, path="$"):
    """Return first exact JSON-value/type difference, or None."""
    if type(expected) is not type(actual):
        return f"{path}: expected {type(expected).__name__}, received {type(actual).__name__}"
    if isinstance(expected, dict):
        if expected.keys() != actual.keys():
            return f"{path}: keys differ; expected {sorted(expected)}, received {sorted(actual)}"
        for key in sorted(expected):
            difference = first_difference(expected[key], actual[key], f"{path}.{key}")
            if difference:
                return difference
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{path}: lengths differ ({len(expected)} != {len(actual)})"
        for number, (left, right) in enumerate(zip(expected, actual)):
            difference = first_difference(left, right, f"{path}[{number}]")
            if difference:
                return difference
    elif expected != actual:
        return f"{path}: expected {expected!r}, received {actual!r}"
    return None


class NativeProcess:
    """Context-managed POSIX native line transport with bounded JSON replies."""

    def __init__(self, engine, *, timeout=5.0, check_invariants=False):
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ValueError("timeout must be finite and between 0 and 60 seconds")
        self.engine = Path(engine).resolve()
        self.timeout = timeout
        args = [str(self.engine), "--memory"]
        if check_invariants:
            args.append("--check-invariants")
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0)
        self._selector = selectors.DefaultSelector()
        self._selector.register(self.process.stdout, selectors.EVENT_READ)
        os.set_blocking(self.process.stdin.fileno(), False)
        self._writer = selectors.DefaultSelector()
        self._writer.register(self.process.stdin, selectors.EVENT_WRITE)
        self._pending = bytearray()
        self._stderr = bytearray()
        self._stderr_lock = threading.Lock()
        self._reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._reader.start()
        self.ready = None

    def _drain_stderr(self):
        try:
            while True:
                data = self.process.stderr.read(4096)
                if not data:
                    break
                with self._stderr_lock:
                    self._stderr.extend(data)
                    if len(self._stderr) > 65536:
                        del self._stderr[:-65536]
        except (OSError, ValueError):
            pass

    @property
    def stderr_tail(self):
        with self._stderr_lock:
            return bytes(self._stderr).decode("utf-8", errors="replace")

    def _read(self, deadline):
        while True:
            newline = self._pending.find(b"\n")
            if newline >= 0:
                if newline > MAX_RESPONSE:
                    raise RuntimeError("Native reply exceeds 4 MiB")
                line = bytes(self._pending[:newline])
                del self._pending[:newline + 1]
                result = strict_json(line.decode("utf-8", errors="strict"))
                if not isinstance(result, dict):
                    raise RuntimeError("Native reply must be a JSON object")
                return result
            if len(self._pending) > MAX_RESPONSE:
                raise RuntimeError("Native reply exceeds 4 MiB")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._selector.select(remaining):
                raise TimeoutError("Native reply exceeded the configured deadline")
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError(f"Native stdout closed before a complete reply; exit={self.process.poll()}")
            self._pending.extend(data)

    def __enter__(self):
        try:
            self.ready = self._read(time.monotonic() + self.timeout)
            required = {"ready": True, "protocol": 1, "durable": False,
                        "sequence": 0, "recovered_records": 0, "truncated_tail_bytes": 0}
            actual = {key: self.ready.get(key) for key in required}
            difference = first_difference(required, actual)
            if difference:
                raise RuntimeError(f"Invalid fresh-memory startup handshake: {difference}")
            return self
        except Exception:
            self.close()
            raise

    def exchange(self, line):
        if not isinstance(line, str) or "\n" in line:
            raise ValueError("A protocol command must be one LF-free string")
        deadline = time.monotonic() + self.timeout
        pending = memoryview(line.encode("utf-8") + b"\n")
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._writer.select(remaining):
                raise TimeoutError("Native input exceeded the configured deadline")
            try:
                written = os.write(self.process.stdin.fileno(), pending)
            except BlockingIOError:
                continue
            if written == 0:
                raise RuntimeError("Native input pipe closed before the command was sent")
            pending = pending[written:]
        return self._read(deadline)

    def close(self, *, require_clean_exit=False):
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=1)
        self._selector.close()
        self._writer.close()
        self._reader.join(timeout=1)
        self.process.stdout.close()
        self.process.stderr.close()
        if require_clean_exit and self.process.returncode != 0:
            raise RuntimeError(f"Native process did not shut down cleanly; exit={self.process.returncode}")

    def __exit__(self, exc_type, exc, tb):
        self.close(require_clean_exit=exc_type is None)


class DifferentialFailure(RuntimeError):
    def __init__(self, report):
        self.report = report
        super().__init__(report["difference"])


def verify_commands(engine, commands, *, seed=None, state_every=1, timeout=5.0):
    """Compare a finite command corpus through a real fresh native process.

    Response comparisons are unconditional. `state_every` controls additional
    STATE requests; the independent model checks its invariants after every
    operation. The returned final_state is useful to an external benchmark.
    """
    commands = list(commands)
    if len(commands) > 50000 or any(not isinstance(c, str) or "\n" in c for c in commands):
        raise ValueError("Supply at most 50000 LF-free command strings")
    if type(state_every) is not int or not 1 <= state_every <= 50000:
        raise ValueError("state_every must be between 1 and 50000")
    oracle = ReferenceEngine()
    actual_hash, expected_hash = hashlib.sha256(), hashlib.sha256()
    codes, replayed, state_checks = Counter(), 0, 0
    index, expected, actual, kind, native = -1, None, None, "startup", None
    started = time.perf_counter()
    try:
        with NativeProcess(engine, timeout=timeout, check_invariants=True) as native:
            expected, actual, kind = oracle.state(), native.exchange("STATE"), "state"
            difference = first_difference(expected, actual)
            state_checks += 1
            if difference:
                raise DifferentialFailure({"difference": difference, "kind": kind})
            for index, command in enumerate(commands):
                expected, kind = oracle.handle(command), "response"
                oracle.check_invariants()
                actual = native.exchange(command)
                difference = first_difference(expected, actual)
                if difference:
                    raise DifferentialFailure({"difference": difference, "kind": kind})
                expected_hash.update((canonical(expected) + "\n").encode("utf-8"))
                actual_hash.update((canonical(actual) + "\n").encode("utf-8"))
                codes[actual["code"]] += 1
                replayed += actual.get("replayed") is True
                if (index + 1) % state_every == 0 or index + 1 == len(commands):
                    expected, actual, kind = oracle.state(), native.exchange("STATE"), "state"
                    state_checks += 1
                    difference = first_difference(expected, actual)
                    if difference:
                        raise DifferentialFailure({"difference": difference, "kind": kind})
            final_state = oracle.state()
            return {
                "format_version": 1, "passed": True, "synthetic": True,
                "seed": seed, "commands": len(commands), "state_checks": state_checks,
                "state_every": state_every, "response_codes": dict(sorted(codes.items())),
                "replayed_responses": replayed, "final_stats": final_state["stats"],
                "final_state": final_state, "final_state_sha256": fingerprint(final_state),
                "native_response_sha256": actual_hash.hexdigest(),
                "oracle_response_sha256": expected_hash.hexdigest(),
                "elapsed_seconds": time.perf_counter() - started,
                "ready": native.ready, "native_invariant_checks": True,
            }
    except (OSError, RuntimeError, ValueError) as exc:
        difference = str(exc)
        if isinstance(exc, DifferentialFailure):
            kind = exc.report["kind"]
        else:
            kind = "transport"
            actual = {"transport_error": difference}
        report = {
            "format_version": 1, "passed": False, "synthetic": True,
            "seed": seed, "kind": kind, "command_index": index,
            "command": commands[index] if index >= 0 else None,
            "commands": commands[:index + 1], "expected": expected, "actual": actual,
            "difference": difference, "state_every": state_every,
            "stderr_tail": native.stderr_tail if native is not None else "",
        }
        raise DifferentialFailure(report) from exc


def minimize_failure(engine, commands, *, max_attempts=40, timeout=5.0, kind=None):
    """Finite deletion-based reduction; not a global minimality guarantee."""
    current, attempts, granularity = list(commands), 0, 2
    while len(current) >= 2 and attempts < max_attempts:
        width = (len(current) + granularity - 1) // granularity
        reduced = False
        for start in range(0, len(current), width):
            candidate = current[:start] + current[start + width:]
            if not candidate or attempts >= max_attempts:
                continue
            attempts += 1
            try:
                verify_commands(engine, candidate, state_every=1, timeout=timeout)
            except DifferentialFailure as exc:
                if exc.report["kind"] != "transport" and (kind is None or exc.report["kind"] == kind):
                    current = candidate
                    granularity = max(2, granularity - 1)
                    reduced = True
                    break
        if not reduced:
            if granularity >= len(current):
                break
            granularity = min(len(current), granularity * 2)
    return {"commands": current, "attempts": attempts, "original_length": len(commands),
            "reduced_length": len(current), "algorithm": "bounded deletion-based delta debugging"}


def write_report(path, report):
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    return str(destination)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--steps", type=int, default=1000)
    parser.add_argument("--state-every", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--trace", help="Replay the commands array from a previous failure JSON")
    parser.add_argument("--output", help="New JSON report destination")
    parser.add_argument("--reduce-attempts", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        if not 0 <= args.reduce_attempts <= 200:
            raise ValueError("reduce-attempts must be between 0 and 200")
        if args.trace:
            path = Path(args.trace)
            if path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("Trace exceeds 16 MiB")
            trace = strict_json(path.read_text(encoding="utf-8"))
            commands = trace["commands"]
            if not isinstance(commands, list):
                raise ValueError("Trace commands must be an array")
            seed, metadata = trace.get("seed"), {"replayed_trace": path.name}
        else:
            commands, metadata = generate_commands(args.seed, args.steps)
            seed = args.seed
        result = verify_commands(args.engine, commands, seed=seed,
                                 state_every=args.state_every, timeout=args.timeout)
        result["workload"] = metadata
        result.pop("final_state")
        if args.output:
            result["saved"] = write_report(args.output, result)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except DifferentialFailure as exc:
        report = exc.report
        if args.reduce_attempts and report["kind"] != "transport" and report["commands"]:
            report["reduction"] = minimize_failure(args.engine, report["commands"],
                                                  max_attempts=args.reduce_attempts,
                                                  timeout=args.timeout, kind=report["kind"])
        destination = args.output or f"matchledger-failure-{args.seed}-{time.time_ns()}.json"
        try:
            saved = write_report(destination, report)
        except OSError as error:
            saved = None
            report["save_error"] = str(error)
        print(json.dumps({"passed": False, "kind": report["kind"],
                          "difference": report["difference"], "saved": saved,
                          **({"save_error": report["save_error"]} if "save_error" in report else {})}),
              file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
