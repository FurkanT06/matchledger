"""Deterministic synthetic command histories; no external market data."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import sys


GENERATOR_VERSION = "1.0.0"


def generate_commands(seed=20261130, steps=1000):
    """Return (LF-free command strings, metadata) for a bounded mixed history."""
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if type(steps) is not int or not 1 <= steps <= 50000:
        raise ValueError("steps must be between 1 and 50000")
    rng = random.Random(seed)
    prefix = [
        ("ADD\tr000000\to000000\tSELL\t100\t5\tGTC", "add"),
        ("ADD\tr000001\to000001\tSELL\t100\t7\tGTC", "add"),
        ("ADD\tr000002\to000002\tBUY\t101\t8\tIOC", "add"),
        ("CANCEL\tr000003\to000001", "cancel"),
        ("ADD\tr000004\to000003\tBUY\t99\t5\tGTC", "add"),
        ("ADD\tr000005\to000004\tSELL\t98\t7\tIOC", "add"),
        ("ADD\tr000002\to000002\tBUY\t101\t8\tIOC", "exact_retry"),
        ("CANCEL\tr000003\to999999", "conflicting_retry"),
        ("CANCEL\tr000006\tmissing", "cancel"),
        ("ADD\tr000007\to000000\tBUY\t90\t1\tGTC", "reused_order_id"),
        ("BOOK\t10", "read"),
        ("ORDER\to000000", "read"),
        ("ADD\tr-invalid\to-invalid\tBUY\t01\t1\tGTC", "invalid"),
    ]
    commands, categories = [], Counter()
    originals = [line for line, kind in prefix if kind in {"add", "cancel", "reused_order_id"}]
    order_ids = [f"o{i:06d}" for i in range(5)]
    request_number, order_number = 8, 5
    for line, kind in prefix[:steps]:
        commands.append(line)
        categories[kind] += 1
    invalid = ["", "PING\textra", "BOOK\t0", "BOOK\t01", "CANCEL\tbad id\to1",
               "ADD\tr-bad\to-bad\tBUY\t100\t0\tGTC", "REPLACE\tx",
               "ADD\tr-bad\to-bad\tBUY\t1000000001\t1\tGTC",
               "ADD\tr-bad\to-bad\tBUY\t100\t1\tFOK", "ORDER\tréjected"]
    while len(commands) < steps:
        choice = rng.random()
        if choice < 0.57:
            reused = bool(order_ids) and rng.random() < 0.06
            if reused:
                order = rng.choice(order_ids)
            else:
                order = f"o{order_number:06d}"
                order_number += 1
                order_ids.append(order)
            request = f"r{request_number:06d}"
            request_number += 1
            side = rng.choice(("BUY", "SELL"))
            price, quantity = rng.randint(85, 115), rng.randint(1, 100)
            tif = "IOC" if rng.random() < 0.30 else "GTC"
            line = f"ADD\t{request}\t{order}\t{side}\t{price}\t{quantity}\t{tif}"
            originals.append(line)
            kind = "reused_order_id" if reused else "add"
        elif choice < 0.73:
            request = f"r{request_number:06d}"
            request_number += 1
            order = rng.choice(order_ids) if rng.random() < 0.8 else f"absent-{request_number}"
            line = f"CANCEL\t{request}\t{order}"
            originals.append(line)
            kind = "cancel"
        elif choice < 0.83:
            line, kind = rng.choice(originals), "exact_retry"
        elif choice < 0.89:
            fields = rng.choice(originals).split("\t")
            if fields[0] == "ADD":
                fields[5] = str(int(fields[5]) + 1)
            else:
                fields[2] += "-other"
            line, kind = "\t".join(fields), "conflicting_retry"
        elif choice < 0.94:
            line, kind = rng.choice(invalid), "invalid"
        else:
            line = rng.choice(("STATS", "PING", f"BOOK\t{rng.randint(1,10)}",
                               f"ORDER\t{rng.choice(order_ids)}"))
            kind = "read"
        commands.append(line)
        categories[kind] += 1
    encoded = ("\n".join(commands) + "\n").encode("utf-8")
    return commands, {
        "synthetic": True, "generator_version": GENERATOR_VERSION,
        "seed": seed, "steps": steps, "categories": dict(sorted(categories.items())),
        "verbs": dict(sorted(Counter(c.split("\t")[0] or "empty" for c in commands).items())),
        "command_bytes": len(encoded), "commands_sha256": hashlib.sha256(encoded).hexdigest(),
        "description": "One synthetic instrument; mixed GTC/IOC, both sides, repeated receipts, ID reuse, cancels, reads, and malformed inputs.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--steps", type=int, default=1000)
    parser.add_argument("--output", help="New TSV destination; otherwise commands go to stdout")
    args = parser.parse_args(argv)
    try:
        commands, metadata = generate_commands(args.seed, args.steps)
        text = "\n".join(commands) + "\n"
        if args.output:
            destination = Path(args.output)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("x", encoding="utf-8", newline="") as stream:
                stream.write(text)
            print(json.dumps({"saved": str(destination), **metadata}, sort_keys=True))
        else:
            sys.stdout.write(text)
            print(json.dumps(metadata, sort_keys=True), file=sys.stderr)
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
