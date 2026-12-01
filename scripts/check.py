#!/usr/bin/env python3
"""Run native, Java, independent-oracle and real-process integration checks."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def checked(command, env):
    print("+ " + " ".join(map(str, command)), flush=True)
    subprocess.run(list(map(str, command)), cwd=ROOT, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--sanitizers", action="store_true")
    parser.add_argument("--no-leak-check", action="store_true", help="Explicitly disable LeakSanitizer on hosts where ptrace prevents it; address/undefined checks remain enabled")
    args = parser.parse_args()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "python") + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")}
    try:
        if not args.no_build:
            checked([sys.executable, "scripts/build.py", *(["--sanitizers"] if args.sanitizers else [])], env)
        checked([ROOT / "build/matchledger-cpp-tests"], env)
        checked(["java", "-XX:-UsePerfData", "--add-modules", "jdk.httpserver", "-ea", "-cp", ROOT / "build/java", "matchledger.GatewayTests"], env)
        checked([sys.executable, "-m", "unittest", "discover", "-s", "python/tests", "-v"], env)
        if args.sanitizers:
            sanitizer_env = {**env, "ASAN_OPTIONS": f"detect_leaks={0 if args.no_leak_check else 1}:abort_on_error=1", "UBSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1"}
            checked([ROOT / "build/matchledger-cpp-tests-sanitized"], sanitizer_env)
            checked([sys.executable, "-m", "matchledger_tools.differential", "--engine", ROOT / "build/matchledger-core-sanitized", "--seed", "20261130", "--steps", "1000"], sanitizer_env)
        print("All requested checks passed.", flush=True)
        return 0
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
