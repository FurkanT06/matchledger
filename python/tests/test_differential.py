"""Generated histories checked against a differently represented reference."""

import unittest

from matchledger_tools.differential import verify_commands
from matchledger_tools.generate import generate_commands
from support import CORE


SEEDS = (0, 1, 2, 7, 42, 99, 711, 1024, 65535, 104729, 20261130, 8675309)


class DifferentialIntegrationTests(unittest.TestCase):
    def test_twelve_histories_compare_every_response_and_complete_state(self):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                commands, _ = generate_commands(seed=seed, steps=1000)
                result = verify_commands(CORE, commands, seed=seed)
                self.assertTrue(result["passed"])
                self.assertEqual(result["commands"], 1000)
                self.assertEqual(result["state_checks"], 1001)
                self.assertEqual(result["native_response_sha256"], result["oracle_response_sha256"])
                self.assertGreater(result["replayed_responses"], 0)

    def test_native_numeric_and_identifier_edges_match_model(self):
        commands = [
            "ADD\tr1\to1\tBUY\t1000000000\t1000000\tGTC",
            "ADD\tr2\to2\tSELL\t1\t1000000\tIOC",
            "ADD\tr3\to3\tBUY\t1000000001\t1\tGTC",
            "ADD\tr4\to4\tBUY\t1\t1000001\tGTC",
            "ADD\tr5\to5\tBUY\t+1\t1\tGTC",
            "ADD\tr6\to6\tBUY\t01\t1\tGTC",
            "ADD\tr7\to7\tBUY\t1\t1\tGTC\textra",
            "CANCEL\tr8\tnonexistent",
            "ADD\t" + "x" * 64 + "\t" + "o" * 64 + "\tBUY\t1\t1\tGTC",
            "ADD\t" + "x" * 65 + "\ttoo-long\tBUY\t1\t1\tGTC",
            "ORDER\toé", "BOOK\t100", "BOOK\t101", "BOOK\t1\r", "STATE", "STATS",
        ]
        result = verify_commands(CORE, commands)
        self.assertTrue(result["passed"])
        self.assertEqual(result["state_checks"], len(commands) + 1)


if __name__ == "__main__":
    unittest.main()
