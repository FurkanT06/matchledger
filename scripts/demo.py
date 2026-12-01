#!/usr/bin/env python3
"""Run a disposable real HTTP matching, retry, restart and crash-recovery demo."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from matchledger_tools.differential import first_difference
from matchledger_tools.oracle import ReferenceEngine
from matchledger_tools.runtime import FAULT_CORE, Gateway, mutation_request, order


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def normal_demo(directory):
    journal = directory / "matching.journal"
    commands = [
        "ADD\tr1\tfirst\tSELL\t100\t4\tGTC",
        "ADD\tr2\tsecond\tSELL\t100\t7\tGTC",
        "ADD\tr3\tworse\tSELL\t105\t8\tGTC",
        "ADD\tr4\tbuyer\tBUY\t105\t13\tIOC",
        "CANCEL\tr5\tworse",
    ]
    reference, steps = ReferenceEngine(), []
    with Gateway(journal) as gateway:
        for command in commands:
            expected = reference.handle(command)
            status, actual, _ = mutation_request(gateway, command)
            require(status == 200 and first_difference(expected, actual) is None, "Demo outcome differs from independent model")
            book = gateway.get("/v1/book?depth=10")[1]
            require(first_difference(reference.handle("BOOK\t10"), book) is None, "Demo book differs from independent model")
            steps.append({"command": command, "http_status": status, "response": actual, "book_after": book})
        stats = gateway.get("/v1/stats")[1]
        status, replay, _ = mutation_request(gateway, commands[3])
        require(status == 200 and replay["replayed"] and replay["sequence"] == 4, "Exact retry did not return original receipt")
        require(gateway.get("/v1/stats")[1] == stats, "Retry altered matching state")
        status, conflict, _ = gateway.post("/v1/orders", order("r4", "buyer", "BUY", 105, 14, "IOC"))
        require(status == 409 and conflict["code"] == "REQUEST_CONFLICT", "Changed retry did not reject identity conflict")
        require(gateway.get("/v1/stats")[1] == stats, "Conflicting retry altered matching state")
    with Gateway(journal) as recovered:
        require(recovered.get("/v1/stats")[1] == stats, "Normal restart did not preserve accounting")
        restart = {"health": recovered.get("/health")[1], "stats": recovered.get("/v1/stats")[1]}
    require(stats["submitted_quantity"] == 32 and stats["matched_quantity"] == 13
            and stats["cancelled_quantity"] == 6 and stats["open_quantity"] == 0,
            "Hand-calculated quantity conservation failed")
    return {"steps": steps, "exact_retry": replay, "changed_retry": conflict,
            "restart": restart, "accounting": "32 submitted = 2 × 13 matched + 6 cancelled + 0 expired + 0 open"}


def crash_demo(directory):
    journal = directory / "crash.journal"
    fault = {"MATCHLEDGER_FAULT_POINT": "after_sync", "MATCHLEDGER_FAULT_REQUEST": "lost-response"}
    payload = order("lost-response", "taker", "BUY", 100, 3)
    with Gateway(journal, binary=FAULT_CORE, env=fault) as gateway:
        require(gateway.post("/v1/orders", order("maker-request", "maker", "SELL", 100, 5))[0] == 200,
                "Crash demo maker was not acknowledged")
        status, uncertainty, _ = gateway.post("/v1/orders", payload)
        require(status == 503 and uncertainty["outcome"] == "unknown" and uncertainty["retry_same_request"] is True,
                "Committed but unanswered request did not report uncertainty")
        require(gateway.get("/health")[1]["ready"] is False, "Failed engine incorrectly remains ready")
    with Gateway(journal) as recovered:
        before = recovered.get("/v1/stats")[1]
        status, replay, _ = recovered.post("/v1/orders", payload)
        after = recovered.get("/v1/stats")[1]
        require(status == 200 and replay["replayed"] is True and replay["sequence"] == 2,
                "Post-crash retry did not recover original outcome")
        require(before == after and after["trades"] == 1 and after["matched_quantity"] == 3,
                "Post-crash retry duplicated a fill")
        book = recovered.get("/v1/book?depth=10")[1]
    return {"fault_binary": "matchledger-test-core (separate test-only build)",
            "fault_point": "after journal fsync, before applying/responding", "observed_http_status": 503,
            "uncertain_response": uncertainty, "recovered_retry": replay,
            "before_retry": before, "after_retry": after, "book_after": book,
            "scope": "Actual process exit and restart; not an arbitrary physical power-loss test."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Optional new JSON trace file; existing files are never overwritten")
    args = parser.parse_args()
    try:
        destination = Path(args.output) if args.output else None
        if destination and destination.exists():
            raise ValueError("Choose a new output path")
        if not FAULT_CORE.is_file() or not (ROOT / "build/java/matchledger/Main.class").is_file():
            raise RuntimeError("Run python scripts/build.py before the demo")
        with tempfile.TemporaryDirectory(prefix="matchledger-demo-") as directory:
            normal = normal_demo(Path(directory))
            crashed = crash_demo(Path(directory))
        result = {"format_version": 1, "passed": True, "synthetic": True,
                  "recorded_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
                  "normal": normal, "crash": crashed}
        if destination:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
        print("PASS: real HTTP executed 4 @ 100, 7 @ 100, then 2 @ 105 in price/time order.")
        print("PASS: exact retry returned the original receipt; changed request returned HTTP 409.")
        print("PASS: " + normal["accounting"])
        print("PASS: crash after fsync reported an unknown outcome; restart and same-ID retry preserved exactly one fill.")
        if destination:
            print("Saved observed trace: " + str(destination))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print("Demo failed: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
