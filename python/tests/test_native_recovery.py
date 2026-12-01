"""Actual native process exits, immutable retries, writer locks, and damaged logs."""

import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
import unittest
import zlib

from matchledger_tools.oracle import ReferenceEngine
from support import CORE, FAULT_CORE, native_run


class NativeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="matchledger-recovery-")
        self.addCleanup(self.directory.cleanup)
        self.journal = Path(self.directory.name) / "journal with spaces.log"

    def successful(self, commands, **kwargs):
        result, responses = native_run(commands, journal=self.journal, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertTrue(responses[0]["ready"])
        self.assertTrue(responses[0]["durable"])
        return responses

    def read_line(self, pipe):
        data = bytearray()
        deadline = time.monotonic() + 5
        while b"\n" not in data:
            remaining = deadline - time.monotonic()
            self.assertGreater(remaining, 0, "Native process did not finish its response line.")
            readable, _, _ = select.select([pipe], [], [], remaining)
            self.assertTrue(readable, "Native response timed out.")
            chunk = os.read(pipe.fileno(), 4096)
            self.assertTrue(chunk, "Native process closed its output early.")
            data.extend(chunk)
        return bytes(data)

    def test_reopen_preserves_full_state_and_original_retry_outcome(self):
        commands = ["ADD\tr1\ta\tSELL\t100\t8\tGTC", "ADD\tr2\tb\tBUY\t100\t3\tIOC", "CANCEL\tr3\ta"]
        oracle = ReferenceEngine()
        expected = [oracle.handle(line) for line in commands]
        first = self.successful([*commands, "STATE"])
        self.assertEqual(first[1:-1], expected)
        self.assertEqual(first[-1], oracle.state())
        before = self.journal.read_bytes()
        later = self.successful(["STATE", commands[1], "STATS"])
        self.assertEqual(later[0]["recovered_records"], 3)
        self.assertEqual(later[1], oracle.state())
        self.assertEqual(later[2], {**expected[1], "replayed": True})
        self.assertEqual(later[3]["trades"], 1)
        self.assertEqual(self.journal.read_bytes(), before)

    def test_real_crash_boundaries_retry_without_duplicate_fills(self):
        maker = "ADD\tseed\tmaker\tSELL\t100\t5\tGTC"
        taker = "ADD\tcrash\ttaker\tBUY\t100\t3\tGTC"
        for point in ("before_append", "after_sync", "before_response"):
            with self.subTest(point=point):
                journal = Path(self.directory.name) / f"{point}.journal"
                result, first = native_run([maker, taker], journal=journal, binary=FAULT_CORE,
                                          env={"MATCHLEDGER_FAULT_POINT": point, "MATCHLEDGER_FAULT_REQUEST": "crash"})
                self.assertEqual(result.returncode, 86, result.stderr.decode(errors="replace"))
                self.assertEqual(len(first), 2, "Only startup and the acknowledged maker may have been printed.")
                result, recovered = native_run(["STATE", taker, "STATE"], journal=journal)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                self.assertEqual(recovered[1]["stats"]["matched_quantity"], 0 if point == "before_append" else 3)
                self.assertEqual(recovered[2]["replayed"], point != "before_append")
                self.assertEqual(recovered[2]["sequence"], 2)
                self.assertEqual(recovered[2]["trades"], [{"maker_id": "maker", "taker_id": "taker", "price": 100, "quantity": 3}])
                self.assertEqual(recovered[3]["stats"]["trades"], 1)
                self.assertEqual(recovered[3]["stats"]["open_quantity"], 2)
                self.assertEqual(recovered[3]["stats"]["submitted_quantity"], 8)

    def test_incomplete_final_record_is_removed_before_further_append(self):
        self.successful(["ADD\tr1\to1\tBUY\t100\t7\tGTC"])
        original = self.journal.read_bytes()
        tail = b"2\t40\t01234567\tADD\tincomplete"
        with self.journal.open("ab") as stream:
            stream.write(tail)
        responses = self.successful(["STATS", "CANCEL\tr2\to1"])
        self.assertEqual(responses[0]["truncated_tail_bytes"], len(tail))
        self.assertEqual(responses[1]["sequence"], 1)
        self.assertEqual(responses[2]["cancelled"], 7)
        repaired = self.journal.read_bytes()
        self.assertTrue(repaired.startswith(original))
        self.assertNotIn(b"incomplete", repaired)
        self.assertEqual(self.successful(["STATS"])[1]["sequence"], 2)

    def test_complete_checksum_corruption_fails_without_rewriting_file(self):
        self.successful(["ADD\tr1\to1\tBUY\t100\t7\tGTC", "ADD\tr2\to2\tSELL\t110\t4\tGTC"])
        original = self.journal.read_bytes()
        damaged = original.replace(b"BUY\t100\t7\tGTC", b"BUY\t100\t8\tGTC", 1)
        self.assertNotEqual(damaged, original)
        self.journal.write_bytes(damaged)
        result, output = native_run(["PING"], journal=self.journal)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, [])
        self.assertEqual(self.journal.read_bytes(), damaged)

    def test_valid_checksum_cannot_hide_a_sequence_gap(self):
        command = b"ADD\tr1\to1\tBUY\t100\t7\tGTC"
        checksum = zlib.crc32(b"2\t" + command)
        data = b"MATCHLEDGER\t1\n" + f"2\t{len(command)}\t{checksum:08x}\t".encode() + command + b"\n"
        self.journal.write_bytes(data)
        result, output = native_run(["STATE"], journal=self.journal)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, [])
        self.assertEqual(self.journal.read_bytes(), data)

    def test_existing_nonjournal_file_is_preserved(self):
        original = b"an ordinary file that must not be overwritten\n"
        self.journal.write_bytes(original)
        result, output = native_run(["PING"], journal=self.journal)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, [])
        self.assertEqual(self.journal.read_bytes(), original)

    def test_one_exclusive_writer_and_clean_lock_release(self):
        first = subprocess.Popen([str(CORE), "--journal", str(self.journal)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            startup = self.read_line(first.stdout)
            self.assertTrue(json.loads(startup)["ready"])
            blocked, output = native_run(["PING"], journal=self.journal)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertEqual(output, [])
            first.stdin.write(b"PING\n")
            first.stdin.flush()
            response = self.read_line(first.stdout)
            self.assertEqual(json.loads(response)["sequence"], 0)
        finally:
            first.communicate(timeout=5)
        self.assertEqual(self.successful(["PING"])[1]["sequence"], 0)

    def test_oversized_protocol_line_cannot_execute_its_suffix(self):
        result, responses = native_run(raw=b"x" * 2000 + b"ADD\tr1\to1\tBUY\t100\t2\tGTC\nPING\nSTATS\n")
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(responses[1], {"ok": False, "code": "INVALID_COMMAND", "sequence": 0})
        self.assertEqual(responses[2], {"ok": True, "code": "OK", "sequence": 0})
        self.assertEqual(responses[3]["active_orders"], 0)

    def test_release_binary_has_no_active_crash_hook(self):
        responses = self.successful(["ADD\tproduction\to1\tBUY\t100\t2\tGTC"],
                                    env={"MATCHLEDGER_FAULT_POINT": "after_sync", "MATCHLEDGER_FAULT_REQUEST": "production"})
        self.assertTrue(responses[1]["ok"])
        self.assertEqual(responses[1]["sequence"], 1)


if __name__ == "__main__":
    unittest.main()
