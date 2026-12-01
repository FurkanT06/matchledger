#!/usr/bin/env python3
"""Run the actual Java gateway and C++ engine on loopback."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def prepare_directory(directory):
    """Create a missing hierarchy and sync each directory entry on POSIX."""
    missing = []
    current = directory
    while not current.exists():
        missing.append(current)
        current = current.parent
    if not current.is_dir():
        raise NotADirectoryError(current)
    for child in reversed(missing):
        child.mkdir(exist_ok=True)
        for path in (child, child.parent):
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--journal", default="data/matchledger.journal")
    parser.add_argument("--queue-capacity", type=int, default=32)
    parser.add_argument("--max-in-flight", type=int, default=64)
    parser.add_argument("--timeout-ms", type=int, default=2000)
    args = parser.parse_args()
    if not (ROOT / "build/matchledger-core").is_file() or not (ROOT / "build/java/matchledger/Main.class").is_file():
        print("Run python scripts/build.py first.", file=sys.stderr)
        return 2
    journal = Path(args.journal).resolve()
    try:
        prepare_directory(journal.parent)
    except OSError as error:
        print(f"Cannot prepare the journal directory: {error}", file=sys.stderr)
        return 2
    command = ["java", "-XX:-UsePerfData", "--add-modules", "jdk.httpserver", "-cp", str(ROOT / "build/java"), "matchledger.Main",
               "--engine", str(ROOT / "build/matchledger-core"), "--journal", str(journal), "--port", str(args.port),
               "--queue-capacity", str(args.queue_capacity), "--max-in-flight", str(args.max_in_flight), "--timeout-ms", str(args.timeout_ms)]
    try:
        return subprocess.call(command, cwd=ROOT)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
